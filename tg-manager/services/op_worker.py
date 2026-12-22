"""Фоновый воркер для выполнения очереди операций (параллельный режим)."""

import asyncio
import collections
import contextlib
import contextvars
import json
import logging
import os
import random
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime as _HealthClaimStamp
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import aiohttp
import asyncpg
from database import db
from services.logger import log_exc_swallow
from services.error_codes import ErrorCode
from services.error_reporting import report_error
from bot.utils.op_helpers import extract_flood_wait
from services import resource_selector
from services import operation_bus as _obus_reg
from services import infra_memory as _infra_mem
from services import account_status as _acc_status
from services import session_simulator
from services import geo_tempo
from services import replica_guard as _rguard
from services import outcome_codes as _outcomes
from services.pacing_engine import get_pacing_engine
from services.secret_masking import mask_bot_token, redact_secrets
from bot.utils.fmt import plural

# aiogram.Bot — только аннотации. Импорт на верхнем уровне тянул весь пакет
# aiogram (десятки секунд на холодном кэше) на каждый тест воркера.
# НЕ использовать `from __future__ import annotations`: dataclass с строковыми
# аннотациями падает в _is_type (`sys.modules.get(cls.__module__) is None`).
if TYPE_CHECKING:
    from aiogram import Bot
else:
    Bot = Any

log = logging.getLogger(__name__)

# Autopost v2: op_type'ы, которым разрешена рекуррентная переочередь (постинг в
# СВОИ каналы/ботов). Аккаунт-действия сюда НЕ входят — чтобы не зациклить.
_RECURRING_OK_OPS = frozenset({
    "quick_post", "mass_publish", "bulk_post_chans", "bulk_post_to_channel",
    "network_broadcast", "run_broadcast", "group_announce", "pin_last_post",
    # Авто-мониторинг флота (services/mini_app_monitor): периодические read-only
    # ПРОВЕРКИ. Безопасно зацикливать — наружу ничего не уходит, аккаунты не
    # меняются; находки идут в пульс (restriction_events). Темп задаёт владелец
    # (repeat_interval_min), предохранитель/тариф/счётчик неудач — на месте.
    "check_accounts_health", "check_owned_restrictions", "check_bot_geoban",
})

# Сколько неудачных кругов подряд расписание переживает, прежде чем остановиться
# совсем. Ноль — прежнее поведение (первый же провал обрывал автопостинг молча).
_RECURRING_MAX_FAIL_STREAK = 3
# Счётчик неудач подряд едет в params следующего круга: отдельной колонки для
# него нет, а params и так копируются из круга в круг. Ключ служебный, поэтому
# с подчёркиванием — исполнители его не читают.
_RECURRING_STREAK_KEY = "_recurring_fail_streak"


# ── Safe DB helpers ──────────────────────────────────────────────────────────
# All DB calls in the worker must be wrapped to prevent a single query failure
# from crashing the entire worker loop or losing operation state.

async def _safe_execute(pool: asyncpg.Pool, query: str, *args, log_ctx: str = "") -> str:
    """Execute a query, return result or 'ERROR' on failure. Never raises."""
    try:
        return await pool.execute(query, *args)
    except Exception as e:
        report_error(e, extra={"context": f"op_worker_execute{log_ctx}", "query": query[:100]})
        log.warning("op_worker DB execute failed%s: %s", log_ctx, e)
        return "ERROR"


async def _mark_progress(pool: asyncpg.Pool, op_id: int, done: int, project_claim=None) -> None:
    """Отметить в операции, сколько единиц работы уже пройдено.

    Полоса прогресса в мини-аппе и в панели операций рисуется ровно по
    done_items/total_items. Исполнитель, который эти счётчики не трогает,
    оставляет полосу на нуле весь прогон: владелец видит «0 из 50 · 0%»
    полчаса подряд и не может отличить работающую операцию от зависшей.
    Счётчик двигаем на единицу ПОЗАДИ факта (перед началом очередной единицы
    отмечаем предыдущие) — так полоса никогда не обгоняет реальность.
    """
    if project_claim is not None:
        await _safe_execute(
            pool,
            "UPDATE operation_queue SET done_items=$1 WHERE id=$2 AND owner_id=$3 "
            "AND claimed_by=$4 AND started_at=$5 AND op_type='deploy_network' AND status='running'",
            max(0, int(done)), op_id, *project_claim, log_ctx=f"[project_progress op={op_id}]",
        )
        return
    await _safe_execute(
        pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
        max(0, int(done)), op_id, log_ctx=f"[progress op={op_id}]",
    )


async def _safe_fetchrow(pool: asyncpg.Pool, query: str, *args, log_ctx: str = "") -> asyncpg.Record | None:
    """Fetch a single row, return None on failure. Never raises."""
    try:
        return await pool.fetchrow(query, *args)
    except Exception as e:
        report_error(e, extra={"context": f"op_worker_fetchrow{log_ctx}"})
        log.warning("op_worker DB fetchrow failed%s: %s", log_ctx, e)
        return None


async def _safe_fetch(pool: asyncpg.Pool, query: str, *args, log_ctx: str = "") -> list[asyncpg.Record]:
    """Fetch multiple rows, return empty list on failure. Never raises."""
    try:
        return await pool.fetch(query, *args)
    except Exception as e:
        report_error(e, extra={"context": f"op_worker_fetch{log_ctx}"})
        log.warning("op_worker DB fetch failed%s: %s", log_ctx, e)
        return []


class JournalUnreadable(RuntimeError):
    """Журнал целей не прочитался — продолжать прогон нельзя: это задвоит дела."""


# Пауза перед вторым чтением журнала. Блип к БД лечится повтором, а длинная
# пауза здесь ничего не стоит: это один запрос на прогон, а не на цель.
_JOURNAL_READ_RETRY_DELAY_S = 0.5


async def _retrying_fetchrow(
    pool: asyncpg.Pool, query: str, *args, log_ctx: str = "",
) -> "asyncpg.Record | None":
    """Однострочное чтение с одним повтором. None — не прочитали и после него.

    Нужно там, где по ОДНОМУ запросу решается судьба операции. Такое чтение
    случается один раз за прогон, поэтому повтор ничего не стоит, а цена
    промаха высокая:

    * итог операции (`_own_journal_coverage`, `_journal_counters`):
      `done_items` обнуляется на каждой новой попытке, и без покрытия из
      журнала доведённая со второй попытки операция объявляется ЧАСТИЧНОЙ —
      владелец получает предложение повторить и эскалацию о работе, которая
      на самом деле сделана;
    * бюджет повторов (`_maybe_requeue`): не прочитали — и ретраевая ошибка
      становится провалом, то есть автоматический повтор подменяется ручным;
    * отмена на закрытии (`_run_op_task`): не прочитали — и отменённая
      владельцем операция закрывается как «выполнена».

    Запасные ответы вызывающих при неудаче не меняются: «частично» на
    неизвестности безопаснее «выполнено», а не поставить повтор безопаснее,
    чем поставить его вслепую. Повтор лишь делает эту неизвестность редкой.
    """
    last: Exception | None = None
    for attempt in (1, 2):
        try:
            return await pool.fetchrow(query, *args)
        except Exception as e:
            last = e
            if attempt == 1:
                await asyncio.sleep(_JOURNAL_READ_RETRY_DELAY_S)
    report_error(last, extra={"context": f"op_worker_fetchrow{log_ctx}"})
    log.error(
        "op_worker: итог операции%s не прочитан (%s) — доведённая работа может "
        "быть названа частичной", log_ctx, last,
    )
    return None


def _note_protective_write_cancelled(
    where: str, log_ctx: str, lost: str,
) -> None:
    """Защитная запись не состоялась из-за ОТМЕНЫ задачи, а не отказа БД.

    Три писателя защиты ловят `except Exception`, а `asyncio.CancelledError` с
    Python 3.8 не `Exception` — поэтому отмена проходила сквозь них без лога и
    без счётчика. Слепыми оказывались ровно наши собственные остановки:
    `shutdown` по SIGTERM и `_stand_down_after_lease_loss` при передаче
    очереди. Хуже всего это для журнала целей: он пишется ПОСЛЕ доставки, а
    `shutdown` возвращает операции в очередь, то есть повторный прогон не
    «возможен», а гарантирован — и сделает цель второй раз.

    ПОЧЕМУ СЧЁТЧИК ОТДЕЛЬНЫЙ И НЕ В `_PROTECTIVE_FAILURE_COUNTERS`. Деплой —
    штатное и частое событие (автодеплой на каждый пуш), а тревога, приходящая
    владельцу на каждый выпуск, перестаёт читаться, и в этом шуме потеряется
    настоящий сбой защиты. Поэтому WARNING и свой счётчик: потеря видна, а
    тревога не обесценена.
    """
    # Дверь одна (`metrics.note_write_cancelled`): иначе у каждого писателя
    # завёлся бы свой текст и свой счётчик, и общая картина «сколько защиты
    # съели наши рестарты» не собиралась бы нигде.
    try:
        from services import metrics as _m

        _m.note_write_cancelled(__name__, where or "unknown", log_ctx, lost)
    except Exception:
        pass


async def _journal_write(
    pool: asyncpg.Pool, query: str, *args, log_ctx: str = "", where: str = "",
) -> str:
    """Записать отметку в журнал целей: один повтор, затем ГРОМКО.

    Журнал — источник правды о том, что уже сделано: по нему двери
    идемпотентности решают, какие цели пропустить на возобновлённом прогоне.
    Писались отметки обычным `_safe_execute`, а он на сбое БД пишет warning и
    возвращает "ERROR" — то есть пропавшая отметка «ok» не оставляла следа, и
    следующий прогон делал эту цель ВТОРОЙ раз: второе сообщение живому
    человеку, второй пост в канал, второе приглашение.

    Симметрично чтению (`_journal_fetch`), но решение другое. Чтение может
    отложить всю работу, потому что ещё ничего не сделано. Запись идёт ПОСЛЕ
    доставки: цель уже отработана, отменять нечего, и падать здесь значило бы
    потерять ещё и остаток прогона. Поэтому повтор (блипы лечатся им), а
    дальше — log.error и счётчик, чтобы риск дубля был виден на графике, а не
    только в логе.
    """
    last: Exception | None = None
    for attempt in (1, 2):
        try:
            return await pool.execute(query, *args)
        except asyncio.CancelledError:
            # Отмену НЕ глотаем (задача, не заметившая отмены, продолжает
            # работать сессией с уже снятой арендой — AUTH_KEY_DUPLICATED),
            # но и молчать о потерянной отметке нельзя.
            _note_protective_write_cancelled(
                where or "journal", log_ctx,
                "отметка о сделанной цели потеряна, повторный прогон сделает "
                "её второй раз")
            raise
        except Exception as e:
            last = e
            if attempt == 1:
                await asyncio.sleep(_JOURNAL_READ_RETRY_DELAY_S)
    report_error(last, extra={"context": f"op_worker_journal_write{log_ctx}",
                              "query": query[:100]})
    log.error(
        "op_worker: отметка в журнале целей не записалась%s (%s) — повторный "
        "прогон может сделать эту цель второй раз", log_ctx, last,
    )
    _reliability_metric("infragram_journal_write_failures_total", where=where or "journal")
    return "ERROR"


async def _journal_writemany(
    pool: asyncpg.Pool, query: str, rows, log_ctx: str = "", where: str = "",
) -> str:
    """То же, что `_journal_write`, но для ПАЧКИ отметок: `executemany`.

    Зачем отдельный писатель, а не цикл по `_journal_write`: пачку пишут там,
    где целей в батче десятки (успешные цели инвайта), и построчная запись
    стоила бы десятков круговых обходов базы на каждом батче. Терять при этом
    нечего: executemany у asyncpg атомарен — либо легли все строки, либо ни
    одна, а значение здесь ровно то же, что у одиночной отметки.

    Гасить исключение вокруг этого вызова не нужно и вредно: писатель их не
    бросает, и `except` вокруг него — мёртвый код, который прячет от читателя
    тот факт, что потеря уже обработана внутри.

    Единственное, что отсюда вылетает, — `asyncio.CancelledError`: она не
    ошибка записи, а остановка задачи, и глотать её нельзя (см.
    `_note_protective_write_cancelled`). Проходила она сквозь писателя и
    раньше, теперь лишь оставляет след.
    """
    last: Exception | None = None
    _rows = list(rows or [])
    if not _rows:
        return "SKIP"
    for attempt in (1, 2):
        try:
            return await pool.executemany(query, _rows) or "INSERT"
        except asyncio.CancelledError:
            _note_protective_write_cancelled(
                where or "journal", log_ctx,
                f"пачка из {len(_rows)} отметок потеряна, повторный прогон "
                "сделает эти цели второй раз")
            raise
        except Exception as e:
            last = e
            if attempt == 1:
                await asyncio.sleep(_JOURNAL_READ_RETRY_DELAY_S)
    report_error(last, extra={"context": f"op_worker_journal_writemany{log_ctx}",
                              "query": query[:100]})
    log.error(
        "op_worker: пачка отметок в журнале целей не записалась%s (%d строк, %s) "
        "— повторный прогон может сделать эти цели второй раз",
        log_ctx, len(_rows), last,
    )
    _reliability_metric("infragram_journal_write_failures_total",
                        where=where or "journal_batch")
    return "ERROR"


async def _retrying_execute(
    pool: asyncpg.Pool, query: str, *args, log_ctx: str = "", where: str = "",
    metric: str = "infragram_requeue_write_failures_total",
    lost: str = "автоматический повтор потерян", returning: bool = False,
    attempts: int = 2,
) -> "str | asyncpg.Record | None":
    """Записать РЕШЕНИЕ о судьбе операции: один повтор, затем громко.

    Отличие от `_journal_write` — в том, что теряется. Там пропадает отметка
    о сделанной цели (риск дубля на повторе), здесь пропадает сам повтор:
    операция, которую ошибка только отложила, остаётся закрытой, и владелец
    узнаёт о ней как о провале, хотя её должен был поднять автомат.

    Падать нельзя: вызывающий уже решил, что делать, и исключение здесь
    заменило бы «не поставили повтор» на «потеряли и исход». Поэтому повтор,
    а дальше log.error и счётчик — чтобы потеря была видна на графике.
    """
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            if returning:
                return await pool.fetchrow(query, *args)
            return await pool.execute(query, *args)
        except asyncio.CancelledError:
            _note_protective_write_cancelled(
                where or "requeue", log_ctx, lost)
            raise
        except Exception as e:
            last = e
            if attempts == 1 and isinstance(e, asyncpg.LockNotAvailableError):
                return "CONTENDED"
            if attempt + 1 < attempts:
                await asyncio.sleep(_JOURNAL_READ_RETRY_DELAY_S)
    if where == "op_close":
        # PostgreSQL's error message/detail can contain the entire result row.
        # Do not retain the exception, query or row in the error reporter here.
        log.error(
            "op_worker: ответ о записи финала не подтверждён%s (%s) — %s",
            log_ctx, type(last).__name__, lost,
        )
    else:
        report_error(last, extra={"context": f"op_worker_decision_write{log_ctx}",
                                  "query": query[:100]})
        log.error(
            "op_worker: решение о судьбе операции не записалось%s (%s) — %s",
            log_ctx, last, lost,
        )
    # Что именно потеряно, решает вызывающий: счётчик повтора и счётчик
    # незаписанного финала поднимают разную тревогу (см. их описания в
    # _PROTECTIVE_FAILURE_COUNTERS), а механика повтора у них одна.
    _reliability_metric(metric, where=where or "requeue")
    return "ERROR"


async def _maintenance_step(name: str, step) -> None:
    """Выполнить ОДИН шаг обслуживания, не утащив за собой остальные.

    Шесть сторожей воркера стояли в одном try: сброс зависших, уборка залипших
    флагов, сироты отмены, алерты о застрявших операциях, продолжение
    расписаний и — последним — алерт о сбое защитных записей. Исключение в
    ЛЮБОМ из них забирало весь остаток круга, и так на каждом круге: одна
    устойчивая ошибка в раннем стороже молча отключала все поздние.

    Цена именно в порядке. Последний сторож — единственный способ, которым
    владелец вообще узнаёт, что защита от повторного РЕАЛЬНОГО действия
    перестала писаться (счётчики живут в памяти процесса, логи он не читает).
    То есть сбой одного сторожа выключал оповещение о сбое остальных — ровно
    тот класс, из-за которого защитные механизмы и объявляются «молча
    отключёнными».

    Отмену пробрасываем: остановка воркера — не ошибка шага.
    """
    try:
        await step()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.exception("op_worker: шаг обслуживания %s упал: %s", name, e)
        _reliability_metric("infragram_maintenance_step_failures_total", where=name)


async def _op_closed_by_us(
    pool: asyncpg.Pool, op_id: int, query: str, *args, log_ctx: str = "",
    final_status: str = "", attempts: int = 2,
) -> bool:
    """Record a terminal queue result; only one acknowledged update proves our write."""
    try:
        res = await _retrying_execute(
            pool, query, *args, log_ctx=log_ctx, where="op_close",
            metric="infragram_op_close_write_failures_total",
            lost="запись исхода не подтверждена", attempts=attempts,
        )
    except asyncio.CancelledError:
        log.warning("op_worker: terminal_write_interrupted op=%d", op_id)
        raise
    if res == "UPDATE 1":
        # This witnesses the database acknowledgement, not wrapper completion,
        # external effects, or a later state. Never include the result payload.
        state = final_status if isinstance(final_status, str) and final_status in op_status.TERMINAL else "unknown"
        log.info("op_worker: terminal_write_confirmed op=%d status=%s", op_id, state)
        return True
    if res == "CONTENDED":
        log.info("op_worker: terminal_write_contended op=%d", op_id)
        return False
    if res == "UPDATE 0":
        # The guard did not match this time. A prior acknowledgement could
        # have been lost, or the row may belong to a new attempt. No authorship.
        log.info("op_worker: terminal_write_no_match op=%d", op_id)
    else:
        log.error("op_worker: terminal_write_unconfirmed op=%d", op_id)
    return False


async def _journal_fetch(
    pool: asyncpg.Pool, query: str, *args, log_ctx: str = "", where: str = "",
) -> list[asyncpg.Record]:
    """Прочитать журнал идемпотентности: один повтор, затем ОТКАЗ работать.

    ПОЧЕМУ ОТДЕЛЬНАЯ ДВЕРЬ, А НЕ `_safe_fetch`. Двери идемпотентности
    (`completed_targets`, `completed_account_targets`, `settled_targets`,
    `completed_steps`) существуют ровно затем, чтобы возобновлённый прогон не
    повторил уже сделанное. Читали они через `_safe_fetch`, а тот на сбое БД
    возвращает ПУСТОЙ список — то есть «ни одна цель ещё не отработана».

    Для возобновлённой рассылки на 380 адресатов это второе сообщение всем,
    кто уже получил первое; для постинга — второй пост в каналы; для
    приглашений — второе приглашение, самая палевная сигнатура продукта и
    самая баноопасная операция. Один сетевой блип к БД стоил ровно этого, а в
    логе оставалась строчка warning, которую никто не читает.

    Поэтому здесь fail-CLOSED, в отличие от большинства чтений воркера:
    сначала повтор (блипы лечатся им), а если и он не прошёл — исключение.
    `_classify_op_error` относит его к 'retry', то есть операция уходит на
    обычный повтор с отсрочкой и доработает позже. Отсрочка дешевле дубля:
    задержку владелец переживёт, второе сообщение живому человеку — нет.

    Формулировка исключения намеренно без слов, которые классификатор считает
    фатальными: иначе операция закрылась бы провалом вместо повтора.
    """
    last: Exception | None = None
    for attempt in (1, 2):
        try:
            return await pool.fetch(query, *args)
        except Exception as e:
            last = e
            if attempt == 1:
                await asyncio.sleep(_JOURNAL_READ_RETRY_DELAY_S)
    report_error(last, extra={"context": f"op_worker_journal{log_ctx}"})
    log.error(
        "op_worker: журнал целей не прочитался%s (%s) — операция уйдёт на "
        "повтор, иначе повторила бы уже сделанное", log_ctx, last,
    )
    _reliability_metric("infragram_journal_read_failures_total", where=where or "journal")
    raise JournalUnreadable(
        "журнал целей недоступен, прогон отложен до повтора") from last


async def _safe_fetchval(pool: asyncpg.Pool, query: str, *args, log_ctx: str = ""):
    """Fetch a single value, return None on failure. Never raises."""
    try:
        return await pool.fetchval(query, *args)
    except Exception as e:
        report_error(e, extra={"context": f"op_worker_fetchval{log_ctx}"})
        log.warning("op_worker DB fetchval failed%s: %s", log_ctx, e)
        return None


_POLL_INTERVAL = 10  # секунд между проверками очереди
_STALE_RUNNING_TIMEOUT_MIN = 60  # операции в running > N минут → reset в pending

def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    """Целое из окружения с зажимом в разумные границы (мусор → default)."""
    try:
        return max(lo, min(int(os.getenv(name, "").strip() or default), hi))
    except (TypeError, ValueError):
        return default


# Потолок параллельных операций ЭТОГО процесса (находка аудита №2).
# Раньше 8 было жёстко зашито и означало ёмкость ВСЕЙ платформы: все клиенты
# делили восемь слотов, и добавить мощности было нечем. Теперь это настройка
# воркера — подняв её или запустив вторую реплику воркера (ROLE=worker), ёмкость
# растёт. Дефолт прежний, чтобы поведение без настройки не изменилось.
_MAX_PARALLEL = _int_env("OP_MAX_PARALLEL", 8, 1, 256)
# Максимум на одного владельца — чтобы один клиент не занял весь воркер.
_MAX_PARALLEL_PER_OWNER = _int_env("OP_MAX_PARALLEL_PER_OWNER", 3, 1, 64)
_MIN_ACCOUNTS_PER_OP = 1     # честный дележ флота: минимум аккаунтов на операцию

# Сколько потерянных отметок «цель сделана» терпит ОДИН проход создающей
# операции, прежде чем остановиться.
#
# Отметку пишет `_journal_done` — с одним повтором на месте, а дальше log.error
# и счётчик. Операцию он сознательно не роняет: цель уже создана, падать
# поздно. Но для СОЗДАЮЩИХ операций (фабрика ботов, фабрика каналов, каналы
# ноды) потерянная отметка значит ровно одно: повтор создаст этот объект второй
# раз. Лишний бот жжёт жёсткий предел BotFather (20 на аккаунт), лишний канал —
# суточный лимит создания и темп, на который смотрит Telegram; удалять и то и
# другое владельцу придётся руками.
#
# Почему не «останавливаться на первой же потере»: типовая причина потери
# мгновенная (занятый пул, блокировка, разрыв соединения на деплое), и через
# секунду запись снова работает. Бросать на третьем элементе пачку из
# пятидесяти значило бы менять одну возможную копию на сорок семь несделанных
# целей — а повтор по журналу ничего не продублирует, он просто отложен.
# Почему не «не останавливаться вовсе»: ДВЕ потери подряд в одном проходе — это
# уже не блип, а неработающая дверь, и каждый следующий созданный объект
# добавляет к повтору ещё одну копию.
_MAX_UNMARKED_PER_PASS = 2

# Сколько времени живой двойник рассылки считается живым (сек).
#
# Запрет второго залпа смотрит на строку в статусе 'running'. Такая строка
# может остаться висеть: процесс умер, а `broadcaster.resume_interrupted`
# поднимает ('pending','running') при старте — но если поднять её больше
# нельзя (токен бота отозван, бот удалён), статус останется 'running'
# навсегда. Без срока давности это значило бы, что ОДНА мёртвая строка
# запрещает владельцу рассылки с этим текстом до конца времён, и снять запрет
# он не может никак. Шесть часов — тот же потолок, что у прогона операции
# (_OP_TIMEOUT_DEFAULT_S): дольше настоящая рассылка не идёт.
_TWIN_LOOKBACK_S = 6 * 3600

# Сколько раз операцию можно воскресить после падения/зависания ВОРКЕРА, прежде
# чем признать её ядовитой. Бюджет отдельный от retry_count: тот тратится на
# повторы по ошибке исполнителя (FloodWait, сеть), и смешивать их нельзя —
# иначе честный повтор после флуда съедал бы живучесть, а ядовитая операция
# пряталась бы за неизрасходованным бюджетом флуда.
#
# Без этого предела операция, которая роняет или вешает сам процесс, воскресала
# БЕСКОНЕЧНО: упала → рестарт → снова подхвачена → снова уронила. Каждый круг
# держал слот параллельности и забирал аккаунты флота, а снаружи это выглядело
# как операция, которая «всегда выполняется».
_MAX_REVIVES = _int_env("OP_MAX_REVIVES", 3, 1, 20)

# БЮДЖЕТ СЧИТАЕТ ВОСКРЕШЕНИЯ БЕЗ ПРОДВИЖЕНИЯ, а не воскрешения вообще
# (schema_v299). Причина: воскрешение случается не только от ядовитой
# операции — рестарт процесса возвращает в очередь ВСЁ, что было в работе, а
# деплой здесь едет на каждый пуш в рабочую ветку. Длинная честная операция
# (инвайт идёт часами, потолок прогона 6 часов) переживала три деплоя и
# гасилась словами «прерывалась и не продвигалась» — слово «не продвигалась»
# код при этом не проверял ни разу.
#
# Отсюда второй предел. `revive_count` стал счётчиком ПОДРЯД идущих
# воскрешений без новой работы и обнуляется продвижением, а `revive_total`
# считает все воскрешения и ограничивает сверху операцию, которая делает одну
# цель и снова роняет воркер: подряд идущие она обнуляет, значит жила бы
# вечно, а каждый её круг забирает слот владельца и роняет работу соседей.
# Предел применяется НЕ ко всякой операции, дошедшей до этого числа
# воскрешений, а только к той, которая за все эти разы сделала не больше одной
# новой цели на воскрешение (`revive_mark <= revive_total`). Иначе предел сам
# стал бы той бедой, которую чинит эта правка: здоровая длинная операция живёт
# по `_OP_CEILING_MAX_LIFETIME_S` до 30 суток, возобновляясь после каждого
# потолка прогона, и за 30 суток деплоев набрала бы любое число воскрешений.
# «Едва двигается» — это и есть описание операции, которая роняет воркер,
# успев сделать одну цель: подряд идущие она обнуляет, но средняя скорость её
# выдаёт.
_MAX_REVIVES_TOTAL = _int_env("OP_MAX_REVIVES_TOTAL", 20, 2, 200)
if _MAX_REVIVES_TOTAL < _MAX_REVIVES:
    # Настройка, в которой абсолютный предел ниже предела подряд идущих,
    # означает «гасить раньше, чем разрешено молчать»: берём больший, иначе
    # второй предел подменял бы первый, и обнуление за продвижение не работало
    # бы вовсе.
    _MAX_REVIVES_TOTAL = _MAX_REVIVES

# Потолок одного прогона операции. Без него исполнитель, зависший на ответе
# Telegram (сеть легла, прокси молчит, вызов без своего timeout), держал слот
# параллельности и арендованные аккаунты БЕСКОНЕЧНО — и был при этом невидим:
# сторож зависших пропускает операции, числящиеся активными в этом процессе
# (_active_op_ids), и алерт о застрявших — по тому же критерию. Лечилось только
# рестартом контейнера.
#
# Дефолт намеренно щедрый: массовым операциям положено идти часами (пейсинг
# против банов), и убить здоровую работу хуже, чем поздно поймать зависшую.
# Типам, которые выбиваются из общего потолка, ставится свой `timeout_sec` в
# OP_REGISTRY (services/operation_bus.timeout_for).
#
# Таймаут классифицируется как временная ошибка (_RETRYABLE_ERRORS), поэтому
# уходит в обычный повтор с backoff и, исчерпав max_retries, честно падает в
# failed — отдельной ветки не нужно.
_OP_TIMEOUT_DEFAULT_S = _int_env("OP_TIMEOUT_SEC", 6 * 3600, 5 * 60, 48 * 3600)

# Сколько операция может НЕ ДВИГАТЬСЯ, прежде чем считать её зависшей.
#
# Потолок времени выше отвечает на вопрос «долго ли», а нужен ответ на вопрос
# «жива ли». Массовой операции положено идти часами — это пейсинг против банов,
# а не болезнь. Зависшая же (сеть легла, прокси молчит, вызов без собственного
# таймаута) до сих пор держала слот параллельности — один из восьми — и
# арендованные аккаунты ВСЕ шесть часов, хотя умерла на пятой минуте. Несколько
# таких, и у владельца почти не остаётся флота и слотов на сутки.
#
# Признак «жива» уже пишется в БД самими исполнителями: done_items растёт после
# каждой взятой цели. Стоял счётчик — операция не работает.
#
# Порог намеренно щедрый: между целями бывают большие паузы (флуд-пауза внутри
# исполнителя, пейсинг инвайта), и убить здоровую работу хуже, чем поздно
# поймать зависшую.
_OP_STALL_MIN = _int_env("OP_STALL_MIN", 90, 10, 24 * 60)
# Как часто смотрим на счётчик. Реже, чем монитор прогресса: это сторож, а не
# индикатор.
_OP_STALL_POLL_S = 60.0

# Через сколько здоровая операция, не уложившаяся в потолок прогона, снова
# встанет в очередь и ПРОДОЛЖИТСЯ с того же места. Небольшая пауза — чтобы слот
# параллельности успели занять другие операции владельца (справедливость), а не
# чтобы наказать длинную работу: для рассылки на десятки часов эти минуты
# ничтожны. Потолок для такой операции — не провал, а граница куска.
_OP_CEILING_RESUME_DELAY_S = _int_env("OP_CEILING_RESUME_DELAY_SEC", 120, 10, 3600)

# Абсолютный предел жизни операции по времени от создания — защита в глубину от
# патологического бесконечного продолжения. На деле недостижим для настоящих
# исполнителей: чтобы дойти до потолка прогона, операция обязана РЕАЛЬНО двигаться
# ~6 часов (иначе её раньше убьёт сторож застоя за 90 мин без движения), а целей
# у неё конечное число. Порог щедрый, чтобы не задеть честную огромную рассылку.
_OP_CEILING_MAX_LIFETIME_S = _int_env(
    "OP_CEILING_MAX_LIFETIME_SEC", 30 * 24 * 3600, 6 * 3600, 365 * 24 * 3600)

def _times(n) -> str:
    """«3 раза», «5 раз» — для текстов предела воскрешений."""
    return f"{n} {plural(n, 'раз', 'раза', 'раз')}"


_POISON_ERROR = (
    "Операция {n} прерывалась вместе с воркером и не дошла до конца — "
    "остановлена, чтобы не занимать флот бесконечно. Запустите её заново."
)
# Второй предел (schema_v299) гасит операцию, которая ПРОДВИГАЕТСЯ, но её
# воскрешали слишком много раз. Своими словами, а не словами первого: сказать
# продвигавшейся операции «не продвигалась» — то же вранье, из-за которого
# предел и переписан.
_POISON_ERROR_TOTAL = (
    "Операцию воскрешали {n}, и за все эти разы она почти не сдвинулась "
    "— остановлена, чтобы не занимать флот бесконечно. Запустите её заново: "
    "уже отработанные цели повтор пропустит."
)

# Почему операция вдруг снова «ожидает». Оба сторожа возвращали её в очередь
# МОЛЧА: в интерфейсе она откатывалась на нулевой прогресс без единого слова, и
# владелец видел ровно то, что выглядит как потерянная работа. Про соседние
# случаи (флуд-пауза, исчерпанный бюджет живучести) ему пишут — здесь пробел.
_REVIVE_AFTER_SILENCE = (
    "Операция не подавала признаков работы дольше {mins} мин — возвращена в "
    "очередь и запустится заново."
)
_REVIVE_AFTER_DEATH = (
    "Процесс, который выполнял операцию, остановился — операция возвращена в "
    "очередь и продолжится на другом (уже сделанное не повторится)."
)


async def _queue_has_columns(pool, *names: str) -> bool:
    """Check the same unqualified queue without taking a lock on the queue."""
    try:
        present = await pool.fetchval(
            """SELECT count(*) FROM pg_catalog.pg_attribute a
                 JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
                WHERE a.attrelid=pg_catalog.to_regclass('operation_queue')
                  AND c.relkind IN ('r','p')
                  AND a.attnum>0 AND NOT a.attisdropped
                  AND a.attname = ANY($1::text[])""",
            list(names), timeout=2.0,
        )
        return present == len(names)
    except Exception as exc:
        log.debug("op_worker: startup catalog check unavailable (%s)", type(exc).__name__)
        return False


async def _ensure_acct_wait_column(pool: "asyncpg.Pool") -> None:
    """Досоздать operation_queue.acct_wait_since, если миграция ещё не доехала.

    Та же причина, что у _ensure_revive_column: деплой и миграции расходятся во
    времени. Без колонки предел ожидания флота просто не наступал бы (операция
    ждала бы дольше положенного) — но лучше досоздать и работать штатно.
    """
    try:
        await pool.execute(
            "ALTER TABLE operation_queue "
            "ADD COLUMN IF NOT EXISTS acct_wait_since TIMESTAMPTZ"
        )
    except Exception as e:
        log_exc_swallow(log, f"op_worker: ensure acct_wait_since column failed: {e}")


async def _ensure_revive_column(pool: "asyncpg.Pool") -> None:
    """Досоздать operation_queue.revive_count, если миграция ещё не доехала.

    create_pool применяет schema_v218, но деплой и миграции расходятся во
    времени; без колонки ОБА сторожа зависших операций падали бы на каждом
    тике, то есть живучесть исчезала целиком вместо того, чтобы ограничиться.
    """
    try:
        await pool.execute(
            "ALTER TABLE operation_queue "
            "ADD COLUMN IF NOT EXISTS revive_count INT NOT NULL DEFAULT 0"
        )
        # Отметка продвижения и общий счёт воскрешений (schema_v299) — по той
        # же причине и той же ценой: без них условие воскрешения не выполнится,
        # и живучесть исчезнет целиком вместо того, чтобы ограничиться.
        await pool.execute(
            "ALTER TABLE operation_queue "
            "ADD COLUMN IF NOT EXISTS revive_mark INT NOT NULL DEFAULT 0"
        )
        await pool.execute(
            "ALTER TABLE operation_queue "
            "ADD COLUMN IF NOT EXISTS revive_total INT NOT NULL DEFAULT 0"
        )
    except Exception as e:
        log_exc_swallow(log, f"op_worker: ensure revive_count column failed: {e}")


async def _ensure_pause_requested_column(pool: "asyncpg.Pool") -> None:
    """Досоздать operation_queue.pause_requested, если миграция ещё не доехала.

    Та же причина, что у двух соседей, но цена выше: колонку читает условие
    отбора в поллере, а `_safe_fetch` при ошибке запроса отдаёт пустой список.
    Без колонки это выглядело бы не как сбой, а как пустая очередь — встала бы
    ВСЯ работа продукта и молча.
    """
    try:
        await pool.execute(
            "ALTER TABLE operation_queue "
            "ADD COLUMN IF NOT EXISTS pause_requested BOOLEAN NOT NULL DEFAULT FALSE"
        )
    except Exception as e:
        log_exc_swallow(log, f"op_worker: ensure pause_requested column failed: {e}")


async def _ensure_claimed_by_column(pool: "asyncpg.Pool") -> None:
    """Досоздать operation_queue.claimed_by (schema_v370), если миграция не доехала.

    Цена та же, что у pause_requested, только хуже: колонку ПИШЕТ отбор
    операций, и без неё `_safe_fetch` вернул бы пустой список — очередь
    молча встала бы целиком.
    """
    if await _queue_has_columns(pool, "claimed_by"):
        return
    try:
        await pool.execute(
            "ALTER TABLE operation_queue ADD COLUMN IF NOT EXISTS claimed_by TEXT")
    except Exception as e:
        log_exc_swallow(log, f"op_worker: ensure claimed_by column failed: {e}")


# Реестр аккаунтов, занятых активными операциями op_worker.
# account_warmer проверяет этот реестр перед использованием аккаунта.
#
# ВАЖНО о роли этого set. Он — БЫСТРЫЙ ЛОКАЛЬНЫЙ фильтр, а НЕ арбитр. Настоящий
# арбитр — аренда в БД (см. _db_claim): только она видна другим репликам. Пока
# процесс один, локального set достаточно; со второй репликой он видит своё
# пустое множество и без БД пустил бы одну сессию в два процесса
# (AUTH_KEY_DUPLICATED). Поэтому захват = локальный фильтр И аренда в БД.
_accounts_in_use: set[int] = set()
_operation_account_locks: dict[int, set[int]] = {}
_accounts_lock = asyncio.Lock()

# ── Совместная работа операций на одном аккаунте (FLEET_SHARED_SESSIONS=1) ──
# Без флага аккаунт держит РОВНО одна операция: вторая ждёт до 20 минут и
# падает «все аккаунты заняты». Владелец просит обратного: живой человек
# совмещает несколько дел, и Telegram видит это как нормальное поведение.
#
# С флагом аккаунт, который держат ОПЕРАЦИИ этого процесса, может взять ещё
# одна операция — до OP_ACCOUNT_MAX_SHARED_OPS одновременно. Почему это не
# AUTH_KEY_DUPLICATED: аренда в БД по-прежнему одна на процесс (её держит
# _accounts_in_use и продлевает renew_leases), а подключение к Telegram у
# аккаунта одно на процесс — общее (services/shared_sessions.py). Делится
# только право слать запросы через него; темп между запросами держит то же
# общее подключение.
#
# Фоновые циклы (прогрев, призрак, пре-флайт) остаются ИСКЛЮЧАЮЩИМИ: аккаунт,
# занятый ими, операции не делят, и наоборот.
#
# _op_shares[acc] — сколько операций держат аккаунт. 0/нет — аккаунт держит
# фоновый цикл (или никто). Освобождение аренды — когда счётчик дошёл до нуля.
_op_shares: dict[int, int] = {}
_MAX_SHARED_OPS = _int_env("OP_ACCOUNT_MAX_SHARED_OPS", 3, 1, 16)
# Операция, в задаче которой идёт код: по ней захват и освобождение аккаунтов
# понимают, ЧЬЮ долю трогать. Ставится в _run_op_task и наследуется дочерними
# задачами (asyncio копирует контекст).
_current_op: "contextvars.ContextVar[int | None]" = contextvars.ContextVar(
    "op_worker_current_op", default=None)
# Exact database attempt supplied by the dispatcher, inherited by child tasks.
_current_dispatch_attempt: "contextvars.ContextVar[tuple | None]" = contextvars.ContextVar(
    "op_worker_dispatch_attempt", default=None)


def shared_ops_mode(owner_id: "int | None" = None) -> bool:
    """Делят ли операции аккаунты (один флаг с общим подключением). Владелец —
    явный или владелец операции из контекста задачи (режим «owners:…»)."""
    try:
        from services import shared_sessions as _ss
        return _ss.enabled(owner_id)
    except Exception:
        return False


class _DailyProvisionalLease:
    def __init__(self, task: asyncio.Task, *, exclusive_pool=None):
        self.task = task
        self.abandoned = False
        self.exclusive_pool = exclusive_pool


# Same local exclusion as a live holder, but never eligible for heartbeat.
# Background checks and the exclusive claim entry point share the quarantine.
_daily_provisional_leases: dict[int, _DailyProvisionalLease] = {}
_MAX_DAILY_PROVISIONALS = 128
_MAX_EXCLUSIVE_PROVISIONALS = 2048
_PROVISIONAL_CAPACITY_POLL_S = 0.2
_daily_lease_snapshot_gate = asyncio.Lock()
_daily_releases_in_flight: dict[int, int] = {}
_background_release_receipts: dict[int, asyncio.Future[bool]] = {}
_quick_health_release_waiters: dict[int, set[asyncio.Future[bool]]] = {}
_quick_health_handoff = contextvars.ContextVar("quick_health_handoff", default=False)
_daily_uncertain_releases: set[int] = set()
_daily_uncertain_release_overflow = False
_MAX_DAILY_UNCERTAIN_RELEASES = 1024


def _guard_daily_admission_during_release_locked(ids: list[int]) -> None:
    for aid in ids:
        _daily_releases_in_flight[aid] = _daily_releases_in_flight.get(aid, 0) + 1


def _settle_guarded_release(ids: list[int], confirmed_ids: set[int]) -> None:
    global _daily_uncertain_release_overflow
    # Installed under _accounts_lock with local removal and retired atomically
    # on the same worker loop. A missing acknowledgement is not a release.
    for aid in ids:
        if aid not in confirmed_ids:
            if len(_daily_uncertain_releases) < _MAX_DAILY_UNCERTAIN_RELEASES:
                _daily_uncertain_releases.add(aid)
            else:
                _daily_uncertain_release_overflow = True
        remaining = _daily_releases_in_flight.get(aid, 0) - 1
        if remaining > 0:
            _daily_releases_in_flight[aid] = remaining
        else:
            _daily_releases_in_flight.pop(aid, None)


async def _finish_daily_guarded_release(ids: list[int]) -> bool:
    """Do not let daily start against a delayed release of an older holder."""
    confirmed_ids: set[int] = set()
    try:
        confirmed = await _db_release(ids) is True
        if confirmed:
            confirmed_ids.update(ids)
        return confirmed
    finally:
        _settle_guarded_release(ids, confirmed_ids)


def _discard_confirmed_holder_locked(aid: int) -> bool:
    """An unfinished daily reservation is not a releasable live session."""
    ticket = _daily_provisional_leases.get(aid)
    if ticket is not None:
        ticket.abandoned = True
        return False
    _accounts_in_use.discard(aid)
    return True


def _abandon_provisionals_and_drain_confirmed_locked() -> list[int]:
    for ticket in _daily_provisional_leases.values():
        ticket.abandoned = True
    held = [int(aid) for aid in _accounts_in_use if aid not in _daily_provisional_leases]
    _accounts_in_use.difference_update(held)
    return held


def _shareable_locked(aid: int, op_id: "int | None") -> bool:
    """Можно ли операции op_id присоединиться к аккаунту (под _accounts_lock)."""
    if op_id is None or aid not in _accounts_in_use or aid in _daily_provisional_leases:
        return False
    n = _op_shares.get(aid, 0)
    if n <= 0 or n >= _MAX_SHARED_OPS:
        return False
    return aid not in _operation_account_locks.get(op_id, set())


def _drop_share_locked(aid: int) -> bool:
    """Снять одну долю операции с аккаунта. True — аккаунт свободен целиком."""
    n = _op_shares.get(aid, 0) - 1
    if n > 0:
        _op_shares[aid] = n
        return False
    _op_shares.pop(aid, None)
    return _discard_confirmed_holder_locked(aid)

# Опциональный пул БД для персистентных обновлений in_operation.
# Устанавливается через init_op_worker_pool() при старте.
_db_pool: "asyncpg.Pool | None" = None
_db_pool_generation = object()

# ── Аренда аккаунта (межпроцессный арбитр) ───────────────────────────────────
# Идентификатор ЭТОЙ реплики. Пишется в op_lease_owner, чтобы:
#   • освобождать только своё (реплика не должна снимать защиту с чужой сессии);
#   • продлевать только своё (heartbeat);
#   • на старте чистить залипшее, не трогая живые аренды соседей.
# Имя одно на процесс и живёт в replica_guard: аренду исполнителя спрашивает
# уже не только этот цикл (опрос ботов в auto_responder — тоже), а два разных
# имени в одном процессе отбирали бы её друг у друга по кругу.
_WORKER_ID = _rguard.WORKER_ID
# Аренда живёт 15 минут и продлевается heartbeat'ом каждый цикл воркера (10 с).
# Упал процесс — аренда истекает сама, и аккаунты возвращаются в оборот без
# 60-минутного сторожа.
_LEASE_TTL_S = 900


# ── Горизонтальный исполнитель (шардированная очередь) ──────────────────────
# По умолчанию очередь разбирает ОДИН процесс — держатель аренды исполнителя
# (`replica_guard`). Это потолок продукта: все операции всех клиентов, все
# клиенты Telethon и ~70 фоновых циклов в одном цикле событий одного ядра.
#
# OP_SHARDED_EXECUTOR=1 снимает потолок: операции разбирают ВСЕ процессы с
# ролью worker/all, каждый до OP_MAX_PARALLEL. Держатель аренды остаётся
# ЛИДЕРОМ — только он гоняет сторожей очереди и фоновые циклы (main.py), а
# остальные только исполняют. Что делает это безопасным:
#   * у каждой запущенной операции есть хозяин — `operation_queue.claimed_by`
#     (worker_id процесса), и сторожа лидера трогают только СВОИ, бесхозные
#     (строки до этой правки) и операции УМЕРШИХ процессов — тех, чей хартбит
#     (`process_heartbeats`) молчит дольше _EXECUTOR_DEAD_S;
#   * операции умершего процесса возвращаются в очередь сразу, а не через
#     60 минут сторожа зависших (`_sweep_dead_executor_ops`);
#   * процесс, у которого операцию забрали (его посчитали мёртвым, пока цикл
#     стоял), гасит свою задачу сам (`_fence_lost_ops`) — второго прогона той
#     же операции нет;
#   * аренды аккаунтов, темп флота, предохранитель и лимит на владельца и так
#     живут в Postgres (лимит держит запрос отбора с FOR UPDATE SKIP LOCKED).
_EXECUTOR_DEAD_S = _int_env("OP_EXECUTOR_DEAD_SEC", 300, 120, 3600)


# Режим особого прохода сторожа зависших: (scope, возраст в мин., метка).
# ContextVar, а не аргумент: сигнатуру `_watchdog_stale(pool, bot=None)` держат
# сторожа набора, а значение живёт ровно в пределах одного вызова.
_stale_mode: "contextvars.ContextVar[tuple | None]" = contextvars.ContextVar(
    "op_worker_stale_mode", default=None)


def sharded_mode() -> bool:
    """Включён ли горизонтальный исполнитель — один источник правды в replica_guard."""
    return _rguard.sharded_executor()


# Предикат «эту запущенную операцию вправе чинить сторож этого процесса».
# Подставляется в WHERE по operation_queue; $self — worker_id процесса,
# $dead — окно молчания хартбита в секундах. Текст — константы, не ввод.
_DEAD_OWNER_SQL = (
    "NOT EXISTS (SELECT 1 FROM process_heartbeats ph "
    "WHERE ph.worker_id = operation_queue.claimed_by "
    "AND ph.last_seen > now() - make_interval(secs => {dead}))"
)


def _repair_scope_sql(scope: "str | None", self_ph: str, dead_ph: str) -> str:
    """SQL-условие по хозяину операции для сторожа.

    None     — без условия (одиночный исполнитель, поведение как раньше);
    'leader' — свои, бесхозные и операции умерших процессов;
    'others' — бесхозные и операции умерших процессов, но не свои;
    'mine'   — только свои (сторож процесса-исполнителя без лидерства);
    'dead'   — только чужие операции умерших процессов.
    """
    dead = _DEAD_OWNER_SQL.format(dead=dead_ph)
    if scope is None:
        return "TRUE"
    if scope == "leader":
        return (f"(claimed_by IS NULL OR claimed_by = {self_ph} OR {dead})")
    if scope == "others":
        # Уборка на старте лидера: свои операции этого процесса живы по
        # определению (worker_id новый на каждый процесс), а у процесса,
        # ставшего лидером не на старте, они прямо сейчас выполняются.
        return (f"((claimed_by IS NULL OR claimed_by <> {self_ph}) "
                f"AND (claimed_by IS NULL OR {dead}))")
    if scope == "mine":
        # Окно хартбита здесь не нужно, но параметр в запросе есть всегда:
        # Postgres не принимает запрос с неиспользованным параметром.
        return f"(claimed_by = {self_ph} AND {dead_ph}::float8 >= 0)"
    if scope == "dead":
        return (f"(claimed_by IS NOT NULL AND claimed_by <> {self_ph} "
                f"AND {dead})")
    raise ValueError(f"неизвестный scope сторожа: {scope!r}")


def init_op_worker_pool(pool: "asyncpg.Pool") -> None:
    """Вызывать один раз при старте, чтобы mark/release синхронизировались с БД."""
    global _db_pool, _db_pool_generation
    if pool is not _db_pool:
        _db_pool_generation = object()
    _db_pool = pool
    # Предохранитель живёт в своём модуле, но общее состояние держит в той же БД —
    # прокидываем ему пул (иначе он молча работал бы только на кэше в памяти).
    from services import op_circuit_breaker as _ocb
    _ocb.set_pool(pool)


async def _db_claim(acc_ids: list[int], *, confirmation_pool=None) -> list[int]:
    """Атомарно взять аренду на аккаунты. Возвращает РЕАЛЬНО захваченные id.

    Единственный межпроцессный арбитр. Один UPDATE ... RETURNING: Postgres
    сериализует конкурирующие обновления строки и перепроверяет WHERE по
    свежей версии, поэтому две реплики физически не могут получить один id.

    Забрать можно свободный аккаунт, аккаунт с истёкшей арендой и СВОЙ
    собственный (идемпотентный повтор). Чужую живую аренду — нельзя.

    FAIL-CLOSED: сбой БД → пустой список. Взять сессию без арбитража опаснее,
    чем не взять: цена ошибки — мёртвый auth-key, а не задержка операции.
    Путь с confirmation_pool сохраняет исход «неизвестно» при потере
    ответа БД: обработчик подтверждения сверит аренду, а не примет сбой
    за отказ. Используется тот же пул, на котором создана отметка.
    """
    if not acc_ids:
        return []
    pool = confirmation_pool if confirmation_pool is not None else _db_pool
    if pool is None:
        # Нет пула (тесты, одиночный процесс без БД) — решает локальный фильтр.
        return list(acc_ids)
    try:
        rows = await pool.fetch(
            """UPDATE tg_accounts
                  SET in_operation   = TRUE,
                      op_lease_owner = $2,
                      op_lease_until = now() + make_interval(secs => $3)
                WHERE id = ANY($1::int[])
                  -- Арбитр — АРЕНДА, а не флаг. `in_operation = FALSE` стоял
                  -- здесь отдельным пропуском, и любой, кто снимал флаг, не
                  -- сняв аренду, отдавал ЖИВУЮ сессию второму исполнителю:
                  -- это AUTH_KEY_DUPLICATED, самая дорогая поломка продукта.
                  -- Все снятия аренды в коде гасят оба поля сразу, поэтому
                  -- свободный аккаунт проходит по `op_lease_until IS NULL`, а
                  -- брошенный — по истёкшему сроку.
                  AND (op_lease_until IS NULL
                       OR op_lease_until < now()
                       OR op_lease_owner = $2)
             RETURNING id""",
            [int(i) for i in acc_ids], _WORKER_ID, float(_LEASE_TTL_S),
        )
        return [int(r["id"]) for r in rows]
    except Exception as e:
        if confirmation_pool is not None:
            raise
        log.error(
            "op_worker: захват аренды не удался (%s) — НИЧЕГО не захватываем "
            "(fail-closed: сессия без арбитража рискует auth-key)", e,
        )
        return []


async def _take_daily_lease(pool, owner_id: int, account_id: int) -> bool | None:
    """Confirm a DB reservation or return None when its outcome is unknown."""
    return await _take_confirmed_background_lease(
        pool,
        """UPDATE tg_accounts
              SET in_operation=TRUE, op_lease_owner=$3,
                  op_lease_until=now()+make_interval(secs => $4)
            WHERE id=$1 AND owner_id=$2
              AND (op_lease_until IS NULL OR op_lease_until<now() OR op_lease_owner=$3)
        RETURNING id""",
        account_id, owner_id, _WORKER_ID, float(_LEASE_TTL_S),
        purpose="Daily",
    )


@dataclass(frozen=True)
class _MonitorLeaseReceipt:
    pool: object
    account_id: int
    owner_id: int
    worker_id: str
    expires_at: _HealthClaimStamp
    row_version: str


async def _take_session_monitor_lease(pool, owner_id, account_id, revision, proxy_url, relay_url,
                                      session_str=None):
    worker_id = _WORKER_ID
    grant = await _take_confirmed_background_lease(
        pool,
        """UPDATE tg_accounts a
              SET in_operation=TRUE, op_lease_owner=$3,
                  op_lease_until=now()+make_interval(secs => $4)
            WHERE a.id=$1 AND a.owner_id=$2 AND a.is_active IS TRUE
              AND a.health_state_revision=$5 AND a.session_str IS NOT NULL
              AND ($8::text IS NULL OR a.session_str = $8::text)
              AND a.cf_relay_url IS NOT DISTINCT FROM $7::text
              AND (SELECT p.proxy_url FROM user_proxies p
                    WHERE p.id=a.proxy_id AND p.is_active IS TRUE)
                    IS NOT DISTINCT FROM $6::text
              AND (a.op_lease_until IS NULL OR a.op_lease_until<now())
        RETURNING a.op_lease_until, a.xmin::text AS lease_row_version""",
        account_id, owner_id, worker_id, float(_LEASE_TTL_S), revision, proxy_url, relay_url,
        session_str,
        purpose="Health monitor", return_receipt=True,
    )
    if grant is None or grant is False:
        return grant
    return _MonitorLeaseReceipt(
        pool, account_id, owner_id, worker_id, grant["op_lease_until"], grant["lease_row_version"],
    )


async def _take_confirmed_background_lease(pool, sql, *args, purpose: str, return_receipt: bool = False):
    confirmed = None
    try:
        async with pool.acquire(timeout=0.5) as conn:
            async with conn.transaction():
                if return_receipt:
                    granted = await conn.fetchrow(sql, *args, timeout=0.5)
                else:
                    granted = await conn.fetchval(sql, *args, timeout=0.5)
            confirmed = granted if return_receipt and granted is not None else granted is not None
    except Exception as exc:
        # Confirmed COMMIT remains known even when pool release/reset failed.
        log.warning("%s session reservation not normally acknowledged (%s)",
                    purpose, type(exc).__name__)
    return confirmed


async def try_claim_daily_background(owner_id: int, account_id: int) -> bool:
    """Reserve an owned account without turning a cancelled waiter into a holder."""
    pool = _db_pool
    return await _claim_confirmed_background_lease(
        pool, owner_id, account_id, lambda: _take_daily_lease(pool, owner_id, account_id))


async def try_claim_session_monitor(pool, owner_id: int, account_id: int, *,
                                    revision: int, proxy_url: str | None,
                                    relay_url: str | None,
                                    session_str: str | None = None) -> bool:
    """Accept only the exact current account on this worker's durable lease pool."""
    if type(revision) is not int or revision < 0:
        return False
    return await _claim_confirmed_background_lease(
        pool, owner_id, account_id,
        lambda: _take_session_monitor_lease(
            pool, owner_id, account_id, revision, proxy_url, relay_url, session_str))


async def _claim_confirmed_background_lease(pool, owner_id: int, account_id: int, start) -> bool:
    if (not pool or pool is not _db_pool or _shutting_down
            or type(owner_id) is not int or not 0 < owner_id < 2**63
            or type(account_id) is not int or not 0 < account_id < 2**63):
        return False
    try:
        # Existing reconciliation and renewal use local snapshots. Do not
        # create a new daily grant between their snapshot and DB mutation.
        async with asyncio.timeout(0.2):
            async with _daily_lease_snapshot_gate:
                async with _accounts_lock:
                    if (account_id in _accounts_in_use or account_id in _daily_provisional_leases
                            or account_id in _daily_releases_in_flight
                            or account_id in _daily_uncertain_releases or _daily_uncertain_release_overflow
                            or sum(t.exclusive_pool is None for t in _daily_provisional_leases.values())
                            >= _MAX_DAILY_PROVISIONALS):
                        return False
                    ticket = _DailyProvisionalLease(asyncio.create_task(start()))
                    _accounts_in_use.add(account_id)
                    _daily_provisional_leases[account_id] = ticket
    except TimeoutError:
        return False
    try:
        # A cancelled waiter must never open a client. Let the transaction reach
        # an observable boundary rather than initiating a competing release.
        granted = await asyncio.shield(ticket.task)
        async with _accounts_lock:
            if _daily_provisional_leases.get(account_id) is not ticket:
                return False
            if ticket.abandoned or granted is None or _shutting_down or pool is not _db_pool:
                ticket.abandoned = True
                return False
            _daily_provisional_leases.pop(account_id)
            if not granted:
                _accounts_in_use.discard(account_id)
            return bool(granted)
    except asyncio.CancelledError:
        ticket.abandoned = True
        raise
    except Exception as exc:
        ticket.abandoned = True
        log.warning("Unexpected background reservation error (%s)", type(exc).__name__)
        return False


async def _release_confirmed_unused_monitor_leases(pool, unused: dict[int, _MonitorLeaseReceipt]) -> set[int]:
    """Release only the exact committed row version that never opened transport."""
    if not unused:
        return set()
    ids = list(unused)
    receipts = list(unused.values())
    try:
        async with pool.acquire(timeout=0.2) as conn:
            rows = await conn.fetch(
                """WITH locked AS MATERIALIZED (
                       SELECT a.id FROM tg_accounts a
                         JOIN unnest($1::bigint[], $2::bigint[], $3::text[],
                                     $4::timestamptz[], $5::text[]) r(id, owner_id, worker_id, expires_at, version)
                           ON a.id=r.id AND a.owner_id=r.owner_id AND a.op_lease_owner=r.worker_id
                          AND a.op_lease_until=r.expires_at AND a.xmin::text=r.version
                        FOR UPDATE OF a SKIP LOCKED
                   )
                   UPDATE tg_accounts a
                      SET in_operation=FALSE, op_lease_until=NULL, op_lease_owner=NULL
                     FROM locked WHERE a.id=locked.id
                    RETURNING a.id""",
                ids, [r.owner_id for r in receipts], [r.worker_id for r in receipts],
                [r.expires_at for r in receipts], [r.row_version for r in receipts], timeout=0.2,
            )
        return {int(row["id"]) for row in rows}
    except Exception as exc:
        log.debug("Unused health reservation release not confirmed (%s)", type(exc).__name__)
        return set()


async def _reap_daily_provisionals(pool) -> None:
    """Reap abandoned tickets; release only exact, confirmed unused health leases."""
    async with _accounts_lock:
        resolved = {
            aid: ticket for aid, ticket in _daily_provisional_leases.items()
            if ticket.abandoned and ticket.task.done()
            and (ticket.exclusive_pool is None or ticket.exclusive_pool is pool)
        }
    if not resolved:
        return
    clear = set()
    inspect = []
    unused = {}
    for aid, ticket in resolved.items():
        try:
            outcome = ticket.task.result()
        except (asyncio.CancelledError, Exception):
            outcome = None
        if outcome is False:
            clear.add(aid)
        else:
            inspect.append(aid)
            if (isinstance(outcome, _MonitorLeaseReceipt) and outcome.pool is pool
                    and outcome.account_id == aid and outcome.worker_id == _WORKER_ID):
                unused[aid] = outcome
    released = await _release_confirmed_unused_monitor_leases(pool, unused)
    clear.update(released)
    inspect = [aid for aid in inspect if aid not in released]
    if inspect:
        try:
            # Lock visible rows before interpreting the lease; a busy row
            # may still be committing the original grant. Missing rows are
            # identified separately from rows skipped by SKIP LOCKED.
            async with pool.acquire(timeout=0.2) as conn:
                rows = await conn.fetch(
                    """WITH requested(id) AS (SELECT unnest($1::bigint[])),
                         locked AS MATERIALIZED (
                           SELECT a.id, COALESCE(a.op_lease_owner=$2
                                    AND a.op_lease_until>=statement_timestamp(),FALSE) AS own_live
                             FROM tg_accounts a JOIN requested r ON r.id=a.id
                            FOR UPDATE OF a SKIP LOCKED
                         )
                         SELECT r.id FROM requested r LEFT JOIN locked l ON l.id=r.id
                          WHERE l.own_live IS FALSE
                             OR NOT EXISTS (SELECT 1 FROM tg_accounts a WHERE a.id=r.id)""",
                    inspect, _WORKER_ID, timeout=0.2,
                )
            clear.update(int(row["id"]) for row in rows)
        except Exception as exc:
            log.debug("Abandoned daily reservation still unconfirmed (%s)", type(exc).__name__)
    async with _accounts_lock:
        for aid in clear:
            if _daily_provisional_leases.get(aid) is resolved.get(aid) and aid in resolved:
                _daily_provisional_leases.pop(aid)
                _accounts_in_use.discard(aid)


async def _db_release(acc_ids: list[int]) -> bool:
    """Снять аренду — ТОЛЬКО со своих аккаунтов.

    Условие по op_lease_owner обязательно: без него рестарт/уборка одной реплики
    снимала бы in_operation с сессий, которые прямо сейчас держит другая.
    op_lease_owner IS NULL — legacy-строки до миграции аренды, их освобождаем.
    """
    if not acc_ids:
        return True
    if not _db_pool:
        return False
    try:
        await _db_pool.execute(
            """UPDATE tg_accounts
                  SET in_operation   = FALSE,
                      op_lease_until = NULL,
                      op_lease_owner = NULL
                WHERE id = ANY($1::int[])
                  AND (op_lease_owner = $2 OR op_lease_owner IS NULL)""",
            [int(i) for i in acc_ids], _WORKER_ID,
        )
        return True
    except Exception as e:
        log.warning("op_worker: снятие аренды не удалось: %s", e)
        return False


async def _db_release_witnessed_background(pool, ids: list[int]) -> set[int] | None:
    """Apply ordinary cleanup but witness only actually worker-held rows."""
    try:
        rows = await pool.fetch(
            """WITH previous AS MATERIALIZED (
                    SELECT id, (in_operation IS TRUE AND op_lease_owner=$2) AS witnessed
                      FROM tg_accounts WHERE id=ANY($1::int[])
                       AND (op_lease_owner=$2 OR op_lease_owner IS NULL)
                     ORDER BY id FOR NO KEY UPDATE
                )
                UPDATE tg_accounts a
                   SET in_operation=FALSE, op_lease_until=NULL, op_lease_owner=NULL
                  FROM previous WHERE a.id=previous.id
                RETURNING a.id, previous.witnessed""",
            ids, _WORKER_ID,
        )
    except Exception as exc:
        log.warning("Background lease release not confirmed (%s)", type(exc).__name__)
        return None
    return {int(row["id"]) for row in rows if row["witnessed"]}


async def renew_leases() -> int:
    """Heartbeat: продлить аренду аккаунтов, которые процесс РЕАЛЬНО держит.

    Вызывается из цикла воркера. Пока процесс жив — его аккаунты не уводят;
    умер — аренды истекают, и флот возвращается в оборот сам.

    КРИТИЧНО: продлеваем ТОЛЬКО те, что сейчас в памяти (`_accounts_in_use`), а НЕ
    все `in_operation=TRUE` с нашим op_lease_owner. Иначе ЗАЛИПШИЙ флаг (операция
    упала/не сняла in_operation, но в памяти держателя уже нет) продлевался бы
    ВЕЧНО — аренда никогда не истекает, и аккаунт навсегда «занят операцией»:
    прогрев стоит (день 0/14), фабрика/операции получают «все аккаунты заняты».
    Флаг без живого держателя в памяти теперь НЕ продлеваем — аренда истекает за
    TTL, и _db_claim/warmup/reconcile забирают аккаунт обратно.

    РАСХОЖДЕНИЕ ЛЕЧИМ, А НЕ ТОЛЬКО ЗАПИСЫВАЕМ. Обратный случай — аккаунт в
    памяти есть, а аренды в БД уже нет (кто-то снял `in_operation`, перебил
    `op_lease_owner`, или наше продление не доходило до базы дольше TTL и
    владелец разморозил флот кнопкой) — раньше заканчивался одной строкой в
    логе. Между этой строкой и катастрофой нет ничего: сессия продолжает
    работать без аренды, и через TTL аккаунт ЗАКОННО забирает другой
    исполнитель — это AUTH_KEY_DUPLICATED, самая дорогая поломка продукта.
    Поэтому на расхождении аренда берётся заново тем же арбитром (`_db_claim`,
    fail-closed): живую аренду соседа он не отбирает, а свободную строку
    возвращает нам, и защита восстанавливается в том же такте heartbeat.
    Не вернулось — вот это и есть настоящий конфликт: его и записываем.

    Возвращает число аккаунтов, аренда которых после такта подтверждённо наша.
    """
    if not _db_pool:
        return 0
    async with _daily_lease_snapshot_gate:
        await _reap_daily_provisionals(_db_pool)
        async with _accounts_lock:
            held = [int(a) for a in _accounts_in_use if a not in _daily_provisional_leases]
        if not held:
            return 0
        try:
            rows = await _db_pool.fetch(
                """UPDATE tg_accounts
                      SET op_lease_until = now() + make_interval(secs => $2)
                    WHERE op_lease_owner = $1 AND in_operation = TRUE
                      AND id = ANY($3::int[])
                 RETURNING id""",
                _WORKER_ID, float(_LEASE_TTL_S), held,
            )
            # RETURNING, а не счётчик строк: чтобы лечить расхождение, нужно знать
            # КАКИЕ аккаунты из него выпали, а не сколько их.
            ours = {int(r["id"]) for r in rows}
            drifted = [a for a in held if a not in ours]
            if not drifted:
                return len(ours)

            regained = set(await _db_claim(drifted))
            if regained:
                log.warning(
                    "op_worker: аренда %d занятых аккаунтов пропала из БД и взята "
                    "заново (сессии работают, второго держателя нет)", len(regained),
                )
                _reliability_metric(
                    "infragram_account_lease_regained_total", len(regained))
            lost = [a for a in drifted if a not in regained]
            if lost:
                log.error(
                    "op_worker: аренда %d из %d занятых аккаунтов не наша и взять "
                    "заново её не удалось — её держит кто-то другой, а операции "
                    "этими сессиями ещё идут", len(lost), len(held),
                )
                _reliability_metric(
                    "infragram_account_lease_renew_drift_total", len(lost))
            return len(ours) + len(regained)
        except Exception as e:
            log.warning("op_worker: продление аренды не удалось: %s", e)
            return 0


# ── Circuit Breaker (аварийный выключатель) ──────────────────────────────────
# ── Предохранитель операций ───────────────────────────────────────────────────
# Автопауза владельца при повторных сбоях вынесена в services/op_circuit_breaker.py
# (распил монолита; там же общий межпроцессный расчёт через таблицу op_circuit_breaker).
# Импортируем имена обратно, чтобы контракт op_worker._circuit_breaker_* / _cb_* /
# circuit_breaker_status и т.п. не менялся. Пул задаётся в init_op_worker_pool ниже.
from services import contact_opt_out as _coo_mod  # noqa: E402
from services.op_circuit_breaker import (  # noqa: E402,F401
    _CIRCUIT_BREAKER_THRESHOLD,
    _CIRCUIT_BREAKER_COOLDOWN,
    _circuit_breaker_state,
    _circuit_breaker_lock,
    _cb_blank,
    _cb_apply,
    _cb_is_open,
    _cb_status,
    _cb_from_row,
    _cb_db_record,
    _cb_db_load,
    _circuit_breaker_record,
    _circuit_breaker_is_open,
    _circuit_breaker_status,
    circuit_breaker_is_open,
    circuit_breaker_status,
)


# Троттлинг объяснения про открытый предохранитель: owner_id -> monotonic-время,
# до которого повторно не пишем. Цепь останавливает ВСЕ операции владельца, и без
# троттлинга он получил бы столько же сообщений, сколько у него операций.
_cb_explained_until: dict[int, float] = {}


async def _explain_circuit_pause(
    pool: "asyncpg.Pool", bot, owner_id: int | None, remaining_s: int
) -> None:
    """Объяснить владельцу, почему его операции вдруг перестали стартовать.

    Предохранитель открывается после череды сбоев и на полчаса откладывает ВСЕ
    операции владельца. Это правильная защита, но до сих пор она срабатывала
    молча: операции уходили в «ожидает» и не стартовали, а причины не было
    нигде. Снаружи это ровно «ничего не работает» — и владелец начинает
    отменять, перезапускать и заводить новые операции, то есть делать именно то,
    от чего цепь его и уберегает.
    """
    if not bot or not owner_id:
        return
    now = time.monotonic()
    until = _cb_explained_until.get(int(owner_id), 0.0)
    if now < until:
        return
    _cb_explained_until[int(owner_id)] = now + max(60, int(remaining_s or 0))
    _mins = max(1, int(remaining_s or 0) // 60)
    await _notify_owner_about_op(
        pool, bot, owner_id,
        f"⏸ <b>Операции приостановлены на {_mins} мин</b>\n\n"
        f"Сработал предохранитель: подряд несколько операций завершились сбоем, "
        f"и продолжать в том же темпе опасно для аккаунтов. Очередь не потеряна "
        f"— операции стартуют сами, когда пауза закончится.\n\n"
        f"Пока идёт пауза, проверьте состояние аккаунтов и прокси: обычно "
        f"причина там.",
        dedup_key=f"circuit:{owner_id}",
    )


async def _release_op_for_circuit(pool: "asyncpg.Pool", op_id: int, cooldown_s: int) -> None:
    """Вернуть операцию в очередь при открытой цепи — с отложенным повтором.

    Поллер атомарно ставит операции status='running' ДО запуска задачи. Если
    цепь открыта, задача выходит, но операция осталась бы 'running' до stale-
    watchdog (60 мин) — держа фантомный слот параллельности владельца и блокируя
    его другие операции, хотя cooldown цепи всего 30 мин. Поэтому возвращаем в
    'pending' с scheduled_for = now()+cooldown+буфер: повтор ровно после cooldown,
    без busy-loop (кандидаты уважают scheduled_for) и без фантомного слота."""
    defer = max(int(cooldown_s), 0) + 5
    await _retrying_execute(
        pool,
        # done_items=0: как retry/watchdog-requeue — при повторном прогоне после
        # cooldown исполнитель считает прогресс заново, иначе done копится поверх
        # прошлого прогона → счётчик done>total (класс #8).
        "UPDATE operation_queue SET status='pending', started_at=NULL, done_items=0, "
        # Новая попытка, а не продолжение ожидания флота: накопленную отметку
        # снимаем. Иначе операция, однажды подождавшая аккаунты, на первом же
        # занятом флоте закрылась бы текстом «не дождались за N мин», где N —
        # время с прошлого раза, а не с этого.
        "acct_wait_since=NULL, "
        "scheduled_for = now() + make_interval(secs => $2) WHERE id=$1"
        f" AND status NOT IN {op_status.sql_terminal_list()}",
        op_id,
        float(defer),
        log_ctx=f"[circuit_release op={op_id}]",
        where="circuit_release",
        lost="операция осталась в 'running' и держит слот владельца до сторожа зависших",
    )


_ACCT_WAIT_MAX_MIN = 20  # сколько ждать свободные аккаунты, потом — провал

# Длинное откладывание, о котором владелец обязан узнать. Короткие технические
# паузы (90с ожидания флота) его не касаются: операция всё равно стартует,
# прежде чем он успеет заметить. Час и дольше — это уже «сегодня не будет».
_DEFER_NOTIFY_MIN_S = _int_env("OP_DEFER_NOTIFY_MIN_SEC", 30 * 60, 60, 24 * 3600)


# Сколько помнить, что о судьбе ЭТОЙ операции владельцу уже сказали. Операция
# живёт часами и переживает несколько деплоев; сутки с запасом покрывают её срок,
# а новая операция получает новый op_id и свой ключ.
_OP_NOTIFY_DEDUP_S = 48 * 3600


def _operation_notice_link(op_id):
    """Existing read-only operation card; keep IDs beyond JS precision exact."""
    if type(op_id) is not int or not 0 < op_id < 2**63:
        return None
    return {"fn": "openOpDetail", "arg": str(op_id) if op_id >= 2**53 else op_id}


def _operation_notice_markup(op_id):
    if _operation_notice_link(op_id) is None:
        return None
    try:
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
        from bot.callbacks import BmCb

        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="📋 Детали операции",
                                 callback_data=BmCb(action="op_detail", op_id=op_id).pack()),
        ]])
    except Exception:
        # A Telegram keyboard problem must not suppress a saved Mini App link.
        log.debug("operation notice markup unavailable op=%s", op_id, exc_info=True)
        return None


def _operation_notice_title(op_id, op_type, state, icon):
    import html
    from bot.utils.op_names import op_name

    name = " ".join(op_name(op_type, fallback="").split())
    short_name = (name[:43] + "…") if len(name) > 44 else name
    type_label = f" · {html.escape(short_name)}" if short_name else ""
    return f"{icon} <b>Операция #{op_id}</b> {state}{type_label}"


async def _notify_operation_accepted(pool, bot, owner_id, op_id, op_type, *,
                                    miniapp_feed_only=False, scheduled=False):
    """Report executor acceptance, not success or a finished action."""
    prediction = ""
    delivery = {}
    if scheduled:
        # Плановую операцию (ферма, фоновые проверки) владелец не запускал, и
        # «принята исполнителем» по ней каждые 15 минут — чистый шум и в
        # Telegram, и в ленте мини-аппа. Об итоге скажет отчёт или сбой.
        return True
    if miniapp_feed_only:
        # The quick-check screen already confirms queueing. Keep the linked
        # acceptance in its history; Telegram is for the actual outcome.
        delivery["miniapp_feed_only"] = True
    else:
        if op_type == "global_presence_channel":
            delivery["defer_operation_start"] = True
        try:
            from services import behavioral_engine as _be

            predicted = await _be.predict_campaign_success(pool, owner_id, op_type)
            if predicted.get("confidence") in ("medium", "high"):
                confidence = "средняя" if predicted["confidence"] == "medium" else "высокая"
                prediction = (f"\nОжидаемый успех: ~{int(predicted.get('success_rate', 0))}% "
                              f"(по истории, уверенность: {confidence})")
        except Exception:
            pass
    return await db.notify_if_enabled(
        pool, bot, owner_id, "op_complete",
        _operation_notice_title(op_id, op_type, "принята исполнителем", "⚙️") + prediction,
        reply_markup=None if miniapp_feed_only else _operation_notice_markup(op_id),
        dedup_key=f"start:{op_id}",
        link=_operation_notice_link(op_id),
        **delivery,
    )


# Одна и та же неудача плановой операции (например, «нет доступных аккаунтов»
# у фермы, которая перезапускается каждые 5 минут) — не чаще раза в 6 часов.
_SCHEDULED_FAIL_DEDUP_S = 6 * 3600


def _scheduled_fail_key(op_type, summary) -> str:
    import hashlib

    # Цифры убираем: «осталось 41» и «осталось 40» — та же проблема.
    norm = re.sub(r"\d+", "#", " ".join(str(summary or "").split()))
    return f"sched_fail:{op_type}:" + hashlib.sha256(norm.encode()).hexdigest()[:16]


async def _scheduled_report_wanted(pool, owner_id, op_type, params, result, final_status, summary) -> bool:
    """Нужен ли владельцу итоговый отчёт об операции.

    Ручной запуск — всегда. Плановый — когда исполнитель сам попросил
    (notify_owner) или операция не удалась; одинаковую неудачу повторяем
    не чаще _SCHEDULED_FAIL_DEDUP_S, иначе фоновый цикл снова заспамит.
    """
    if not isinstance(params, dict):
        return True
    if not isinstance(result, dict):
        result = {}
    # Ручной запуск или явный notify_owner — отчёт всегда. Плановый без
    # notify_owner дальше решается по исходу (успех/отмена молча, провал —
    # с дедупом).
    if not (params.get("scheduled") and not result.get("notify_owner")):
        return True
    if op_status.is_productive(final_status) or op_status.normalize(final_status) == op_status.CANCELLED:
        return False
    try:
        return await db.notify_dedup_ok(pool, owner_id, _scheduled_fail_key(op_type, summary),
                                        _SCHEDULED_FAIL_DEDUP_S)
    except Exception:
        return True


async def _notify_operation_failed_attempt(pool, bot, owner_id, op_id, op_type, final_status, error, retry_info):
    from bot.utils.owner_error import owner_error

    return await db.notify_if_enabled(
        pool, bot, owner_id, "op_complete",
        _operation_notice_title(op_id, op_type, op_status.label(final_status), op_status.icon(final_status))
        + f"\n<code>{owner_error(error)}</code>{retry_info}"
          "\n\nОткройте детали, чтобы проверить результат и доступные действия.",
        reply_markup=_operation_notice_markup(op_id),
        dedup_key=f"fail:{op_id}",
        link=_operation_notice_link(op_id),
    )


async def _notify_owner_about_op(
    pool: "asyncpg.Pool", bot, owner_id: int | None, text: str,
    dedup_key: str | None = None, op_id: int | None = None,
) -> None:
    """Сказать владельцу о судьбе его операции. Никогда не бросает.

    Пути отложенного возврата в очередь не проходят через общий блок финальных
    уведомлений в _run_op_task — он ниже по коду, а они делают `return`. Из-за
    этого целый класс исходов уходил в тишину: операция проваливалась «флот
    занят» вообще без единого слова владельцу, а флуд-пауза на 48 часов
    выглядела как «ожидает» без объяснения, почему.
    """
    if not bot or not owner_id:
        return
    # Анти-повтор в notify_if_enabled живёт В ПАМЯТИ ПРОЦЕССА и окно у него
    # минута, поэтому для судьбы операции он не работает дважды: Railway
    # перезапускает процесс на каждом деплое (и операция возвращается в очередь
    # ровно по этой причине), а между двумя откладываниями одной операции
    # проходят десятки минут. Владелец получал одно и то же сообщение заново
    # после каждого рестарта и на каждом круге — ровно та жалоба, из-за которой
    # в db.py появился персистентный анти-спам. Исход операции — событие
    # однократное, поэтому окно берём большое.
    if dedup_key:
        try:
            if not await db.notify_dedup_ok(
                pool, owner_id, f"op:{dedup_key}", _OP_NOTIFY_DEDUP_S):
                return
        except Exception:
            # Fail-open: сбой анти-спама не повод молчать о судьбе операции.
            log_exc_swallow(log, f"op_worker: анти-повтор {dedup_key} не сработал")
    try:
        # Строка в ленте мини-аппа ведёт в саму операцию: без этого владелец
        # читал «Операция #412» и шёл искать её руками через очередь.
        _delivered = await db.notify_if_enabled(
            pool, bot, owner_id, "op_complete", text,
            reply_markup=_operation_notice_markup(op_id), dedup_key=dedup_key,
            link=_operation_notice_link(op_id))
    except Exception:
        log_exc_swallow(log, f"op_worker: уведомление владельцу {owner_id} не ушло")
        _delivered = False
    # Доставка не удалась по ВРЕМЕННОЙ причине — отметку снимаем, иначе окно
    # (48 часов) сгорело бы на одном сетевом блипе, и единственный отчёт о
    # работе аккаунтов владельца не дошёл бы вообще. Отказ, который повторять
    # бессмысленно (заблокированный бот), сюда не попадает: notify_if_enabled
    # отвечает на него True.
    if dedup_key and _delivered is False:
        try:
            await db.notify_dedup_forget(pool, owner_id, f"op:{dedup_key}")
        except Exception:
            # Единственный незащищённый await в функции, которая обещает
            # «никогда не бросает», — и срабатывал он ровно в беду: снимать
            # отметку приходится, когда доставка НЕ удалась, то есть когда с
            # сетью и БД уже плохо. Исключение отсюда уходило вызывающему, а
            # там оно дороже всего: закрытие операции по бюджету живучести
            # стоит в цикле ПЕРЕД общим возвратом зависших в очередь, и одно
            # такое исключение отменяло оживление ВСЕХ операций на круге.
            log_exc_swallow(
                log, f"op_worker: отметка анти-повтора {dedup_key} не снята")


_PRIVATE_FACTORY_RUNNING_ADMISSION = (
    " AND op_type='bulk_create_channels' "
    "AND params->'_confirmed_private_roster_v1'='true'::jsonb"
)


async def _requeue_owned_health_wait(
    pool, op_id: int, owner_id: int, claimed_at, defer_s: int, *, bot, reason: str,
) -> None:
    """Retire only the builtin health attempt whose fleet wait was observed."""
    from datetime import datetime, timedelta, timezone
    from services import account_health_verdict as verdict

    attempt_sql = (
        "id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4 "
        "AND op_type='check_accounts_health' AND status='running'"
    )
    attempt = (op_id, owner_id, _WORKER_ID, claimed_at)
    row = await _safe_fetchrow(
        pool, "SELECT acct_wait_since FROM operation_queue WHERE " + attempt_sql + verdict.NO_SAVED_RECEIPT,
        *attempt, log_ctx=f"[owned_health_wait op={op_id}]",
    )
    if row is None:
        return
    since = row["acct_wait_since"]
    if since is not None:
        since_utc = since if since.tzinfo is not None else since.replace(tzinfo=timezone.utc)
        waited = datetime.now(timezone.utc) - since_utc
        if waited > timedelta(minutes=_ACCT_WAIT_MAX_MIN):
            await _finish_fleet_starved_op(
                pool, op_id, owner_id, waited_min=int(waited.total_seconds() // 60),
                bot=bot, current_reason=reason, health_wait_attempt=(claimed_at, since),
            )
            await verdict.settle_deferred_intent(pool, *attempt, blank_receipt_only=True)
            return
    saved = await _retrying_execute(
        pool,
        # Страж `status='running'` — отдельной AND-клаузой в самом литерале:
        # иначе он спрятан в `attempt_sql`, и храповик «нет записи статуса без
        # защиты от терминального» эту защиту не видит.
        "UPDATE operation_queue SET status='pending', started_at=NULL, claimed_by=NULL, done_items=0, "
        "acct_wait_since=COALESCE(acct_wait_since, now()), "
        "last_error=COALESCE(NULLIF($6, ''), last_error), "
        "scheduled_for=now()+make_interval(secs => $5) WHERE " + attempt_sql
        + " AND status='running'"
        + " AND acct_wait_since IS NOT DISTINCT FROM $7" + verdict.NO_DEFERRED_INTENT + verdict.NO_SAVED_RECEIPT,
        *attempt, float(defer_s), str(reason or "")[:300], since,
        log_ctx=f"[owned_health_wait op={op_id}]", where="requeue_no_accounts",
        lost="возврат проверки аккаунтов по ожиданию флота не подтверждён",
    )
    if saved == "UPDATE 0":
        await verdict.settle_deferred_intent(pool, *attempt, blank_receipt_only=True)


async def _requeue_op_no_accounts(
    pool: "asyncpg.Pool", op_id: int, defer_s: int = 90,
    bot=None, owner_id: int | None = None, reason: str = "",
    factory_wait: set[int] | None = None, factory_claimed_at=None,
    factory_unconfirmed: bool = False,
    health_wait_claimed_at=None,
) -> None:
    """Флот временно занят другими операциями — вернуть op в очередь с задержкой,
    а не проваливать. Ограничено по времени: если операция ждёт свободные
    аккаунты дольше _ACCT_WAIT_MAX_MIN — провалить (без вечного цикла).

    Это делает параллельные операции «живой очередью»: конкурентная операция не
    падает «все аккаунты заняты», а мягко ждёт и стартует, когда флот освободится
    (после честного дележа большинство операций стартуют сразу).

    ОТСЧЁТ ИДЁТ ОТ НАЧАЛА ОЖИДАНИЯ, А НЕ ОТ ПОСТАНОВКИ. Раньше предел считался
    от created_at, и для операции, запускаемой сразу, разница была незаметна. Но
    отложенный пост, поставленный утром на вечер, очередной круг рекуррентного
    автопостинга, повтор после флуд-паузы (PeerFlood откладывает на 48 часов) и
    операция, возвращённая предохранителем, к моменту запуска заведомо старше
    двадцати минут. ПЕРВАЯ же встреча с занятым флотом проваливала их мгновенно
    с текстом «не дождались свободных аккаунтов» — хотя не ждали нисколько.
    Владелец видел отложенную рассылку, упавшую ровно в назначенное время, без
    единой попытки.

    Отметка живёт в acct_wait_since (schema_v220): scheduled_for каждое
    откладывание сдвигает вперёд, started_at обнуляется здесь же, а retry_count
    тратится на повторы по ошибке исполнителя — переиспользовать нечего.

    `reason` — ПРИЧИНА, с которой исполнитель попросил повтор, его словами.
    Сюда приходит не только занятый флот: исполнитель просит повтор и когда
    BotFather ограничил создание ботов, и когда не прочитался список уже
    обработанных целей (лучше отложить, чем отправить дважды). Причина
    запоминается в `last_error`, потому что по истечении предела её сообщают
    владельцу: раньше ему на любой из этих случаев писали «все аккаунты N мин
    были заняты другими операциями» — и он шёл разгружать очередь вместо того,
    чтобы смотреть на настоящую помеху.
    """
    if health_wait_claimed_at is not None:
        if owner_id is not None:
            await _requeue_owned_health_wait(
                pool, op_id, owner_id, health_wait_claimed_at, defer_s, bot=bot, reason=reason,
            )
        return

    import datetime as __dt
    factory_scope = ()
    if factory_unconfirmed:
        if not owner_id or factory_claimed_at is None:
            return
        factory_scope = (owner_id, _WORKER_ID, factory_claimed_at)
    row = await _safe_fetchrow(
        pool, ("SELECT acct_wait_since, pause_requested, requires_approval FROM operation_queue WHERE id=$1"
               if factory_scope else "SELECT acct_wait_since FROM operation_queue WHERE id=$1") + (
            " AND owner_id=$2 AND claimed_by=$3 AND started_at=$4 AND status='running'"
            + _PRIVATE_FACTORY_RUNNING_ADMISSION if factory_scope else ""),
        op_id, *factory_scope, log_ctx=f"[requeue_no_acc op={op_id}]")
    if factory_scope and row is None:
        return  # Can't confirm this attempt is still the one authorized to wait.
    # Колонки может ещё не быть (деплой опередил миграцию) — тогда row=None и
    # операция просто продолжает ждать. Ждать дольше положенного безопаснее, чем
    # провалить работу владельца из-за отставшей миграции.
    waiting_since = row["acct_wait_since"] if row else None
    owner_interrupted = bool(factory_scope and row and (row["pause_requested"] or row["requires_approval"]))
    if waiting_since is not None and not owner_interrupted:
        if waiting_since.tzinfo is None:
            waiting_since = waiting_since.replace(tzinfo=__dt.timezone.utc)
        waited = __dt.datetime.now(__dt.timezone.utc) - waiting_since
        if waited > __dt.timedelta(minutes=_ACCT_WAIT_MAX_MIN):
            if factory_scope:
                # The bounded automatic wait ended without a confirmed fault.
                # Keep the exact private plan resumable instead of calling it
                # failed or automatically retrying indefinitely.
                await _retrying_execute(
                    pool,
                    "UPDATE operation_queue SET "
                    "status=CASE WHEN pause_requested THEN 'paused' "
                    "WHEN requires_approval THEN 'waiting_approval' ELSE 'paused' END, "
                    "scheduled_for=CASE WHEN pause_requested OR requires_approval "
                    "THEN scheduled_for ELSE NULL END, "
                    "last_error=CASE WHEN pause_requested OR requires_approval "
                    "THEN last_error ELSE $5 END, "
                    "acct_wait_since=NULL, claimed_by=NULL, started_at=NULL "
                    "WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4 "
                    "AND status='running'" + _PRIVATE_FACTORY_RUNNING_ADMISSION,
                    op_id, *factory_scope,
                    "Проверка аккаунтов не подтвердилась вовремя. Задача на паузе; "
                    "план и прогресс сохранены.",
                    log_ctx=f"[private_factory_wait_pause op={op_id}]",
                    where="private_factory_wait_pause",
                )
            else:
                await _finish_fleet_starved_op(
                    pool, op_id, owner_id,
                    waited_min=int(waited.total_seconds() // 60), bot=bot,
                    current_reason=reason)
            return
    wake = None
    if factory_wait and owner_id and factory_claimed_at is not None:
        from services.factory_dispatch_hint import QUEUE_WAIT_REASON, lease_wake

        if reason == QUEUE_WAIT_REASON:
            wake = lease_wake(pool)
    # Bind the optional wake to the deadline written by this exact attempt.
    # A later SELECT could acquire the owner's new schedule.
    owned = (owner_id, _WORKER_ID, factory_claimed_at) if wake else factory_scope
    fence = (" AND owner_id=$4 AND status='running' AND claimed_by=$5 "
             "AND started_at=$6") if owned else ""
    if factory_scope:
        fence += _PRIVATE_FACTORY_RUNNING_ADMISSION
    if wake:
        fence += " RETURNING scheduled_for"
    # A confirmed private Factory did not execute on unreadable admission.
    # Preserve its durable prefix and use ordinary cadence, not a hint.
    if factory_scope:
        owner_gate = "pause_requested IS TRUE OR requires_approval IS TRUE"
        state = ("CASE WHEN pause_requested THEN 'paused' "
                 "WHEN requires_approval THEN 'waiting_approval' ELSE 'pending' END")
        progress_sql = ""
        clock = f"CASE WHEN {owner_gate} THEN NULL ELSE COALESCE(acct_wait_since, now()) END"
        next_run = f"CASE WHEN {owner_gate} THEN scheduled_for ELSE now() + make_interval(secs => $2) END"
    else:
        state = "'pending'"
        progress_sql = "done_items=CASE WHEN op_type='global_presence_channel' THEN done_items ELSE 0 END, "
        clock = "COALESCE(acct_wait_since, now())"
        next_run = "now() + make_interval(secs => $2)"
    saved = await _retrying_execute(
        pool,
        (f"UPDATE operation_queue SET status={state}, started_at=NULL, "
         if factory_scope else "UPDATE operation_queue SET status='pending', started_at=NULL, ")
        + f"{progress_sql}acct_wait_since = {clock}, "
        # Последняя причина нужна владельцу, если очередь так и не стартует.
        "last_error = COALESCE(NULLIF($3, ''), last_error), "
        f"scheduled_for = {next_run} WHERE id=$1"
        f" AND status NOT IN {op_status.sql_terminal_list()}" + fence,
        op_id, float(defer_s), str(reason or "")[:300], *owned,
        returning=bool(wake),
        log_ctx=f"[requeue_no_acc op={op_id}]",
        where="requeue_no_accounts",
        lost="возврат в очередь по занятому флоту потерян — операция осталась в 'running'",
    )
    if wake and saved and not isinstance(saved, str):
        try:
            await wake.remember(op_id, owner_id, saved["scheduled_for"], factory_wait)
        except Exception as exc:
            log_exc_swallow(log, f"private Factory wait checkpoint op={op_id}: {exc}")


# Сколько секунд флуд-паузы ещё имеет смысл переждать ПРЯМО В ПРОГОНЕ.
# Telegram отдаёт FloodWait и на десятки секунд, и на часы. Короткую паузу
# дешевле переждать на месте; длинную — нельзя: прогон держит слот
# параллельности (один из восьми) и арендованные аккаунты всё это время, не делая
# ничего. Флот при этом простаивает, а с введением потолка прогона такой сон ещё
# и съедает его целиком, обрывая всю операцию.
_FLOOD_INLINE_MAX_S = _int_env("OP_FLOOD_INLINE_MAX_SEC", 15 * 60, 30, 6 * 3600)

# Шаг, которым дробится пауза внутри прогона, чтобы отмена владельца не
# ждала её конца. Пятнадцать секунд — это три запроса в минуту на спящую
# операцию, да и те снимает кэш `_is_cancelled` (5с).
_CANCEL_PAUSE_STEP_S = 15.0

# Запас между разрешённой паузой и окном застоя: шаг опроса сторожа плюс
# джиттер, который пути флуда добавляют к паузе (до минуты).
_STALL_PAUSE_GRACE_S = 5 * 60


def _inline_pause_cap(pause_s: int, stall_min: int) -> int:
    """Сколько прогону РАЗРЕШЕНО стоять на месте, чтобы сторож застоя его не снял.

    Два предела судят по одному признаку — движению `done_items`. Сторож
    (`_OP_STALL_MIN`) прерывает прогон, который не двигается; а
    `bounded_flood_sleep`, наоборот, разрешает прогону стоять, выдерживая
    назначенную Telegram паузу. Диапазоны env пересекаются: `OP_STALL_MIN=10`
    вместе с `OP_FLOOD_INLINE_MAX_SEC=3600` — оба значения внутри
    задокументированных пределов — давали операцию, которую сторож прерывает за
    то, что она соблюдает правила платформы. Снаружи это «операция сама падает
    на флуде», и тем чаще, чем честнее продукт выжидает паузу.

    Побеждает сторож. Владелец, поставивший узкое окно, хочет быстро узнавать о
    зависших прогонах, и расширять окно за него неправильно. Длинную паузу и не
    надо пересиживать занятым слотом: `_defer_op_for_flood` возвращает операцию
    в очередь, и она сама продолжится, когда пауза истечёт, пропустив уже
    отработанные цели по журналу. То есть ограничение паузы не ждёт меньше, чем
    просил Telegram, — оно только меняет, чем занят воркер, пока пауза идёт.

    Пол в 30 секунд — тот же, что у самой настройки: обнулить паузу внутри
    прогона нельзя, иначе каждая короткая заминка откладывала бы операцию,
    а перезапуск дороже, чем переждать полминуты.
    """
    return min(int(pause_s), max(30, int(stall_min) * 60 - _STALL_PAUSE_GRACE_S))


_FLOOD_INLINE_MAX_S = _inline_pause_cap(_FLOOD_INLINE_MAX_S, _OP_STALL_MIN)

# Потолок на ОТДЕЛЬНЫЙ запрос к Telegram. Коннект ограничен своим таймаутом,
# но мёртвый прокси чаще отдаёт не отказ, а half-open сокет: TCP установлен,
# ответа нет и не будет, и запрос не возвращается никогда — операция стоит,
# держа слот и арендованный флот. Значение щедрое намеренно: живой Telegram
# отвечает за секунды, ложный таймаут увёл бы цель в лишний повтор.
_OP_REQUEST_TIMEOUT = 45

# Анти-детект публикации ССЫЛОК на каналы. Одна и та же ссылка, ушедшая в десятки
# каналов залпом (~30с шаг), — прямая сигнатура искусственного буста: целевой
# канал сносят «почти сразу». Когда в тексте есть ссылка на канал, межканальный
# разнос поднимается до этого безопасного минимума (плюс джиттер в цикле), а сама
# форма ссылки варьируется на канал (services/link_vary). Настраивается env.
_LINK_SAFE_MIN_DELAY_S = _int_env("PUBLISH_LINK_MIN_DELAY_SEC", 90, 15, 3600)


def _reliability_metric(name: str, value: float = 1.0, **labels) -> None:
    """Счётчик механизма надёжности. Никогда не бросает и ничего не ждёт.

    Срабатывания этих механизмов раньше жили только в логах: снаружи операция
    просто «не доехала», а понять, прервана она по времени, отложена платформой
    или остановлена как ядовитая, можно было лишь чтением логов постфактум.
    """
    try:
        from services import metrics as _m

        _m.inc(name, {k: str(v) for k, v in labels.items() if v is not None}, value)
    except Exception:
        pass


# Буфер объявленной паузы сверх самого сна: сторож застоя опрашивает раз в
# минуту, а `done_items` после паузы двинется только по завершении следующей
# цели. Без буфера тик сторожа, попавший в этот зазор, обрывал здоровый прогон.
_PAUSE_WATCHDOG_BUFFER_S = 90.0


async def cancellable_pause(
    pool: "asyncpg.Pool", op_id: int | None, seconds: float, where: str = "",
) -> float:
    """Пауза СВОЕГО цикла исполнителя, которая замечает отмену владельца.

    Исполнители, спящие не через `bounded_flood_sleep` (кампания ЛС: пейсинг,
    тихие часы, флуд-паузы), объявляли паузу сторожу застоя и дальше спали
    одним `asyncio.sleep`. Отмена доходит опросом на витке цикла, поэтому
    владелец, нажавший «Отменить», всю паузу видел операцию работающей, а
    флот — занятым арендованными аккаунтами. Ровно тот разрыв, который для
    пауз ВНУТРИ прогона уже закрыт `_pause_watching_for_cancel`; здесь он
    закрыт для пауз МЕЖДУ целями.

    Прерывать такую паузу безопасно только там, где следом идёт виток цикла
    (он начинается с проверки отмены) или явная проверка на месте — то же
    условие, что и у `_pause_watching_for_cancel`.

    Возвращает фактически проспанное: меньше заказанного — пауза прервана
    отменой.
    """
    if op_id is None or not seconds or seconds <= 0:
        return 0.0
    declare_op_pause(op_id, float(seconds) + _PAUSE_WATCHDOG_BUFFER_S)
    try:
        return await _pause_watching_for_cancel(pool, int(op_id), float(seconds), where)
    finally:
        # `_pause_watching_for_cancel` снимает объявление за собой, поэтому
        # буфер на один виток сторожа объявляем заново.
        declare_op_pause(op_id, _PAUSE_WATCHDOG_BUFFER_S)


async def bounded_flood_sleep(
    seconds: float, where: str = "", *, pool=None, op_id: int | None = None,
) -> float:
    """Переждать флуд-паузу ВНУТРИ прогона, но не дольше _FLOOD_INLINE_MAX_S.

    Зачем предел. Пауза назначается ОДНОМУ аккаунту за ОДНО действие, а этот сон
    останавливает весь прогон: слот параллельности (один из восьми) и все
    арендованные аккаунты простаивают, хотя следующая цель обычно идёт через
    другой аккаунт и другой канал. Сон на несколько часов ради одного
    упёршегося аккаунта — это простой флота, а не осторожность.

    Ограничение НЕ обходит лимиты Telegram: штраф аккаунту уже записан в
    flood_engine, и дальше его держат пейсинг и карантин — то есть само
    флудившее действие раньше срока не повторяется. Ограничивается ровно то,
    сколько прогон стоит на месте.

    Там, где ждать надо всю паузу целиком, операция откладывается через
    _defer_op_for_flood: ждёт очередь, а не занятый слот.

    Возвращает фактическую длительность сна — чтобы вызывающий мог её залогировать.
    """
    want = max(0.0, float(seconds or 0))
    actual = min(want, float(_FLOOD_INLINE_MAX_S))
    if want > actual:
        log.warning(
            "op_worker%s: флуд-пауза %.0fс урезана до %.0fс — прогон не должен "
            "держать слот и флот столько времени",
            f" {where}" if where else "", want, actual,
        )
        _reliability_metric("infragram_flood_sleep_truncated_total", where=where or "unknown")
    if actual > 0:
        if pool is not None and op_id:
            return await _pause_watching_for_cancel(pool, int(op_id), actual, where)
        await asyncio.sleep(actual)
    return actual


async def _pause_watching_for_cancel(
    pool: "asyncpg.Pool", op_id: int, seconds: float, where: str = "",
) -> float:
    """Переждать паузу, НЕ пропустив отмену владельца. Возвращает проспанное.

    РАЗРЫВ, который это закрывает. Отмена доходит до исполнителя опросом: все
    исполнители спрашивают `_is_cancelled` на каждой цели. А пауза Telegram
    пересиживается одним `asyncio.sleep` длиной до `_FLOOD_INLINE_MAX_S` (по
    умолчанию четверть часа) — и всё это время отмена не замечается. Владелец
    нажал «Отменить», операция ещё четверть часа показана работающей и держит
    арендованные аккаунты. Ровно то поведение, из-за которого владелец
    «начинает отменять и запускать заново, добирая новых ограничений» — так
    про молчание в паузе и написано у `_defer_op_for_flood`.

    Выйти из паузы раньше безопасно НЕ везде: у вызывающего следом может идти
    повтор реального действия. Поэтому дробление включается параметрами
    (`pool`, `op_id`) у тех вызовов, где после паузы идёт либо следующий виток
    цикла (а он начинается с проверки отмены), либо явная проверка на месте.

    Паузу Telegram это не укорачивает: штраф аккаунту уже записан в
    flood_engine, и держат его пейсинг с карантином. Короче становится только
    простой флота по отменённой операции.
    """
    step = max(0.05, float(_CANCEL_PAUSE_STEP_S))
    waited = 0.0
    # Сторож застоя судит по движению `done_items`, а эта пауза его как раз и
    # не двигает. Самая долгая из них — пауза между группами у Growth Agent:
    # 10–20 минут, и губернатор растягивает её до четырёх раз, то есть до 80
    # минут при окне сторожа 90 (а окно владелец вправе сузить до 10). Без
    # объявления сторож обрывал прогон за соблюдение собственного анти-бан
    # темпа: прогресс обнулялся, бюджет живучести горел, и здоровая операция
    # в итоге объявлялась ядовитой. Дедлайн у объявления свой, поэтому
    # исполнитель, зависший ПОСЛЕ паузы, по-прежнему будет снят.
    _declared_pause_until[int(op_id)] = time.monotonic() + float(seconds)
    try:
        return await _pause_steps(pool, op_id, seconds, where, step)
    finally:
        _declared_pause_until.pop(int(op_id), None)


async def _pause_steps(
    pool: "asyncpg.Pool", op_id: int, seconds: float, where: str, step: float,
) -> float:
    """Сама дробная пауза: шаг сна, затем проверка отмены (см. вызывающего)."""
    waited = 0.0
    while waited < seconds:
        chunk = min(step, seconds - waited)
        await asyncio.sleep(chunk)
        waited += chunk
        if waited >= seconds:
            break
        if await _is_cancelled(pool, op_id):
            log.info(
                "op_worker%s: op=%d отменена во время паузы — выходим через "
                "%.0fс вместо %.0fс, аккаунты освобождаются",
                f" {where}" if where else "", op_id, waited, seconds,
            )
            _reliability_metric("infragram_flood_pause_cut_by_cancel_total",
                                where=where or "unknown")
            break
    return waited


async def _note_flood_penalty(
    pool: "asyncpg.Pool", acc_id: int, wait_s: float, action: str,
    op_id: int | None = None,
) -> None:
    """Записать назначенную Telegram паузу в flood_engine.

    bounded_flood_sleep обещает, что урезанная пауза лимиты Telegram не
    обходит: «штраф аккаунту уже записан в flood_engine». Для части
    исполнителей это было неправдой — FloodWait попадал только в отчёт
    («пропущен») и в журнал целей, а в движок темпа не доходил. Аккаунт
    выглядел отдохнувшим: следующая операция брала его сразу и шла за новым
    штрафом, а флот (resource_selector, fleet_pulse, подборщики
    flood_engine) не знал, что аккаунт под паузой.

    fail-open: сбой записи не валит публикацию, но остаётся в логе.
    """
    try:
        if int(wait_s or 0) <= 0:
            return
        from services.flood_engine import record_flood

        await record_flood(pool, int(acc_id), int(wait_s), action, op_id)
    except Exception:
        log_exc_swallow(log, f"op_worker {action}: запись флуд-штрафа не сработала")


def _flood_cooldown_left(acc_id: int) -> float:
    """Сколько секунд аккаунту ещё нельзя работать после FloodWait (0.0 — можно).

    Пауза Telegram назначается АККАУНТУ на метод, а не цели, поэтому
    следующая цель тем же аккаунтом внутри окна — это повторный запрос в
    паузу: Telegram вернёт новый FloodWait и продлит штраф. Прогоны,
    перебирающие цели одним аккаунтом, спрашивают этот остаток перед каждой
    целью.

    fail-open: без движка темпа (или при сбое) возвращаем 0.0 — лучше
    работать, чем встать из-за вспомогательного сигнала. Остаток живёт в
    памяти процесса, то есть после рестарта он забывается; дальше аккаунт
    держат карантин и пейсинг, а сам Telegram ответит FloodWait повторно.
    """
    try:
        from services.flood_engine import seconds_until_ready

        return max(0.0, float(seconds_until_ready(int(acc_id))))
    except Exception:
        log_exc_swallow(log, "op_worker: остаток флуд-паузы не прочитан")
        return 0.0


# Статусы, с которыми аккаунт не годится для действия. Берутся из словаря
# `account_status.DEAD_STATUSES` — единственного места, где этот набор живёт.
# Своя копия здесь уже разъезжалась: в словарь добавили `deleted` и `frozen`,
# а копия осталась из четырёх статусов, и одиночный исполнитель считал такой
# аккаунт живым, тогда как массовая дверь его отсекала.
_DEAD_ACC_STATUSES = tuple(sorted(_acc_status.DEAD_STATUSES))


async def _single_account_parked(
    pool: "asyncpg.Pool", acc_id: int, *, summary_key: bool = False,
    op_class: str | None = None,
) -> dict | None:
    """Проверить, можно ли вообще брать этот аккаунт; иначе — готовый отказ.

    Одиночные исполнители (объявление в группы, публикация в каналы аккаунта,
    папка-чатлист, гигиена аккаунта) достают аккаунт сырым SELECT по id —
    владелец указал конкретный, выбирать не из чего. Но мимо единой двери
    `resource_selector.select_all_active` терялись ДВА её фильтра:

      * `cooldown_until` — пауза, назначенная Telegram. Массовые исполнители
        аккаунт в паузе не берут даже при явном выборе (include_ids идёт вместе
        с respect_cooldown), а одиночные шли в окно паузы за новым штрафом.
      * `acc_status` — spamblock/banned/session_expired/deactivated. Проверки
        `is_active=TRUE` для этого не хватает: спамблок ставит статус, но
        аккаунт остаётся активным, и операция работала с заведомо мёртвой
        сессией.

    Пауза — не вина владельца, поэтому это `requeue` с `defer_s`: операция
    дождётся конца паузы и продолжится сама. Мёртвый статус — `failed` с
    понятной причиной: ждать нечего.

    `summary_key=True` — для прологов, которые отдают текст в `summary`.
    `op_class` — класс операции по риску (`account_clearance`): спам-блок и
    заморозка не останавливают то, что Telegram им разрешает (выйти из чатов,
    прочитать диалоги, почистить контакты), а отказ называет причину словами.
    Fail-open: сбой чтения не отказывает в операции.
    """
    _st = ""
    _db_left = 0.0
    try:
        row = await _safe_fetchrow(
            pool,
            "SELECT COALESCE(acc_status, 'active') AS st, "
            "GREATEST(0, COALESCE("
            "EXTRACT(EPOCH FROM (cooldown_until - NOW())), 0)) AS cd_left "
            "FROM tg_accounts WHERE id=$1",
            int(acc_id))
        if row:
            _st = str(row["st"] or "")
            _db_left = float(row["cd_left"] or 0)
    except Exception:
        log_exc_swallow(log, f"op_worker: статус аккаунта {acc_id} не прочитан")
        return None

    if _st in _DEAD_ACC_STATUSES:
        from services import account_clearance as _clear

        _ok, _why = _clear.check(_clear.conditions_of(_st), op_class)
        if _ok:
            _st = ""
    if _st in _DEAD_ACC_STATUSES:
        _text = (f"Аккаунт в состоянии «{_st}» — операция остановлена, "
                 f"чтобы не работать мёртвой сессией")
        if op_class is not None and _st in _acc_status.RESTRICTED_STATUSES:
            _text = (f"Аккаунт в состоянии «{_acc_status.ru_label(_st)}»: {_why}. "
                     f"Операция остановлена, чтобы не нарваться на новое ограничение")
        return {"status": "failed", "ok": 0, "failed": 0,
                ("summary" if summary_key else "reason"): _text,
                "reason": _text}

    # Берём строжайший из двух источников: в БД пауза долговечна (переживает
    # рестарт), в памяти процесса — свежее (её мог записать текущий прогон).
    _left = max(_db_left, _flood_cooldown_left(int(acc_id)))
    if _left > 0:
        _text = (f"Telegram назначил аккаунту паузу {int(_left) // 60 + 1} мин — "
                 f"операция продолжится автоматически")
        log.info("op_worker: аккаунт %d под паузой ещё %.0fс — операция ждёт в очереди",
                 int(acc_id), _left)
        return {"status": "requeue", "defer_s": int(_left) + 60,
                ("summary" if summary_key else "reason"): _text,
                "reason": _text}
    return None


@contextlib.asynccontextmanager
async def _receipt_snapshot(pool_or_conn):
    """Соединение для чтения итога отменённой операции.

    Из пула — отдельная транзакция REPEATABLE READ только на чтение: обход
    семьи повторов и подсчёт журнала видят один снимок.

    Если вызывающий передал СВОЁ соединение (отмена внутри его транзакции,
    так делает services/instagram_campaign.control_campaign), читать надо на
    нём же: отдельное соединение не увидит ещё не закоммиченный status=
    'cancelled' и откажет. До 16.12.2026 здесь безусловно звался
    pool.acquire(), у Connection его нет, и итог отмены рассылки Instagram
    не записывался вовсе ('Connection' object has no attribute 'acquire').
    Уровень изоляции чужой начатой транзакции поменять нельзя, поэтому на этом
    пути чтение идёт в точке сохранения транзакции вызывающего: строку
    операции он уже держит FOR UPDATE.
    """
    if hasattr(pool_or_conn, "acquire"):
        async with pool_or_conn.acquire() as conn, conn.transaction(
                isolation="repeatable_read", readonly=True):
            yield conn
    else:
        async with pool_or_conn.transaction():
            yield pool_or_conn


async def _complete_receipt_counts(
    pool, op_id: int, owner_id: int, *, family_evidence: list[dict] | None = None,
) -> tuple[int, int]:
    """Read one complete, owner-scoped journal snapshot, or refuse to report."""
    fields = ("id, op_type, journal_pruned, "
              "(jsonb_typeof(params) IS DISTINCT FROM 'object') AS params_invalid, "
              "(dead_letter_receipt_due_at IS NOT NULL AND result IS NULL) AS receipt_pending")
    if family_evidence is not None:
        fields += ", params::text AS params_text"
    budget = _obus_reg.RETRY_FAMILY_MAX
    depth_limit = _obus_reg.RETRY_CHAIN_MAX
    async with asyncio.timeout(3):
        async with _receipt_snapshot(pool) as conn:
            parents: set[int] = set()
            cursor = op_id
            op_type = None
            # Walk parents by PK. A non-canonical pointer must not turn a
            # broken lineage into a plausible empty root.
            for _ in range(depth_limit + 1):
                row = await conn.fetchrow(
                    "SELECT " + fields + ", params ? 'retry_of_op' AS linked, "
                    "params->>'retry_of_op' AS parent "
                    "FROM operation_queue WHERE id=$1 AND owner_id=$2 "
                    "AND ($3::boolean IS FALSE OR status='cancelled')",
                    cursor, owner_id, cursor == op_id,
                )
                if (not row or row["journal_pruned"] or row["receipt_pending"] or row["params_invalid"]
                        or (op_type is not None and op_type != row["op_type"])):
                    raise JournalUnreadable("Operation receipt ancestry unavailable")
                op_type = row["op_type"]
                parents.add(cursor)
                if not row["linked"]:
                    break
                raw = row["parent"]
                if (not isinstance(raw, str) or not raw.isascii() or not raw.isdecimal()
                        or len(raw) > 10 or raw.startswith("0") or int(raw) > 2147483647
                        or int(raw) in parents):
                    raise JournalUnreadable("Operation receipt ancestry invalid")
                cursor = int(raw)
            else:
                raise JournalUnreadable("Operation receipt ancestry too deep")

            # Explore only owned descendants, including same-owner siblings.
            # Every transfer has an overflow sentinel; never count a truncated
            # family. The deadline covers connection acquisition and all reads.
            family = {cursor}
            if family_evidence is not None:
                family_evidence.append({"id": cursor, "params_text": row["params_text"]})
            frontier = [str(cursor)]
            for depth in range(depth_limit + 1):
                left = budget - len(family)
                rows = await conn.fetch(
                    "SELECT " + fields + " FROM operation_queue WHERE owner_id=$1 "
                    "AND params->>'retry_of_op'=ANY($2::text[]) LIMIT $3::int",
                    owner_id, frontier, left + 1,
                )
                if not rows:
                    break
                if depth == depth_limit or len(rows) > left:
                    raise JournalUnreadable("Operation receipt family exceeds bounds")
                frontier = []
                for row in rows:
                    child = int(row["id"])
                    if (row["op_type"] != op_type or row["journal_pruned"] or row["params_invalid"]
                            or row["receipt_pending"] or child in family):
                        raise JournalUnreadable("Operation receipt family incomplete")
                    family.add(child)
                    if family_evidence is not None:
                        family_evidence.append({"id": child, "params_text": row["params_text"]})
                    frontier.append(str(child))
            if not parents <= family:
                raise JournalUnreadable("Operation receipt family inconsistent")
            counts = await _retrying_fetchrow(
                conn,
                "SELECT count(*) FILTER (WHERE ok) AS ok_n, "
                "       count(*) FILTER (WHERE NOT ok) AS failed_n "
                "  FROM (SELECT target,bool_or(status='ok') AS ok FROM operation_log "
                "         WHERE op_id=ANY($1::bigint[]) AND target IS NOT NULL "
                + _obus_reg.REAL_TARGET_SQL +
                "           AND status IN ('ok','error') GROUP BY target) t",
                sorted(family), log_ctx=f"[journal_counters op={op_id}]",
            )
            if counts is None:
                raise JournalUnreadable("Operation receipt totals not confirmed")
            return int(counts["ok_n"]), int(counts["failed_n"])


async def _journal_counters(
    pool: "asyncpg.Pool", op_id: int, *, recovery_owner_id: int | None = None,
    terminal_cancelled: bool = False, family_evidence: list[dict] | None = None,
) -> "tuple[int, int]":
    """Сколько ЦЕЛЕЙ закрыто успехом и сколько ошибкой — по журналу операции.

    Единственный источник правды об объёме сделанного, когда исполнитель
    оборвался исключением: своих счётчиков он вернуть не успел, и операция,
    взявшая 150 целей из 380, закрывалась ровным 'failed' без единой цифры.

    Считаем по цели, а не по строкам журнала: у одной цели может быть и
    'error', и следующий за ним 'ok' (ретрай внутри прогона) — тогда верный
    итог «успех», а не «успех и провал». Строки со статусом 'info' —
    примечания исполнителя, а не приговор цели, поэтому в счёт не идут.
    Читаем всю цепочку повторов, как completed_targets, но ТЕРПИМО: здесь не
    дверь идемпотентности, а отчёт. У двери неполная семья означает «работы не
    было», то есть дубль реального действия, и она откладывает прогон
    (`journal_op_ids` строгий). Отчёт дублей не делает: не прочитали цепочку —
    посчитаем по журналу этой операции, что честнее отказа от цифр вообще.

    Для уже отменённой строки запасной итог не нужен: можно дождаться
    читаемого журнала и не сохранять ложный ноль навсегда. На этом пути
    проверяем принадлежность строк журнала владельцу.
    """
    if terminal_cancelled:
        if recovery_owner_id is None:
            raise JournalUnreadable("Cancelled receipt owner not established")
        return await _complete_receipt_counts(
            pool, op_id, recovery_owner_id, family_evidence=family_evidence,
        )
    strict = recovery_owner_id is not None
    owner_scope = (
        " AND op_id IN (SELECT id FROM operation_queue WHERE owner_id=$2 "
        "AND id = ANY($1::bigint[])) " if strict else ""
    )
    try:
        row = await _retrying_fetchrow(
            pool,
            "SELECT count(*) FILTER (WHERE ok) AS ok_n, "
            "       count(*) FILTER (WHERE NOT ok) AS failed_n "
            "  FROM (SELECT target, bool_or(status='ok') AS ok "
            "          FROM operation_log "
            "         WHERE op_id = ANY($1::bigint[]) AND target IS NOT NULL "
            + _obus_reg.REAL_TARGET_SQL + owner_scope +
            "           AND status IN ('ok', 'error') "
            "         GROUP BY target) t",
            await _obus_reg.retry_family_ids(pool, op_id, strict=strict),
            *((recovery_owner_id,) if strict else ()),
            log_ctx=f"[journal_counters op={op_id}]")
    except Exception:
        if strict:
            raise
        log_exc_swallow(log, f"op_worker: журнал целей op={op_id} не прочитан")
        return 0, 0
    if not row:
        if strict:
            raise RuntimeError("итоги журнала отменённой операции не прочитаны")
        return 0, 0
    # Разбор итогов тоже под защитой: обычный отчёт сохраняет запасной
    # ответ (0, 0), а восстановление ждёт следующее чтение.
    # оба вызова этого помощника стоят на путях закрытия операции, причём на
    # пути падения — ВНУТРИ обработки чужого исключения. Вторичная ошибка там
    # не диагностика, а потеря отчёта: операция осталась бы в 'running' до
    # сторожа, держа слот параллельности владельца.
    try:
        return int(row["ok_n"] or 0), int(row["failed_n"] or 0)
    except (KeyError, TypeError, ValueError, IndexError):
        if strict:
            raise
        log_exc_swallow(log, f"op_worker: итоги журнала op={op_id} не разобраны")
        return 0, 0


async def _declare_total_items(pool: "asyncpg.Pool", op_id: int, n: int) -> None:
    """Объявить размер цели операции — ОДИН РАЗ, на первом прогоне.

    ПОЧЕМУ НЕ ПРОСТО UPDATE. Исполнители ставят `total_items` по списку, с
    которым идут работать, а список на ВОЗОБНОВЛЁННОМ прогоне короче: двери
    идемпотентности выбрасывают цели, взятые прошлыми прогонами. Инвайт писал
    этот укороченный размер поверх прежнего, и цель операции уменьшалась под
    владельцем.

    Чем это кончалось. 380 целей, первый прогон взял 177 и ушёл в повтор по
    флуд-паузе. Второй прогон видит 203 новых, пишет `total_items=203`, берёт
    из них 50 и упирается в суточные лимиты аккаунтов. На закрытии покрытие
    журнала (227 целей за все прогоны) оказывается БОЛЬШЕ укороченной цели,
    проверка недобора `done < total` не срабатывает — и операция, сделавшая
    227 из 380, уходит владельцу с зелёной галочкой «выполнено». Ровно для
    этого случая существует статус 'partial': работа была, но не доведена.

    Разбор исхода опирается на то, что `total_items` — это замах ПЕРВОГО
    прогона (см. `_own_journal_coverage`), поэтому и объявляем его только
    тогда, когда журнал этой операции ещё пуст. Исполнители, которые журнал не
    пишут, ведут себя как раньше: у них покрытие всегда 0.
    """
    if await _own_journal_coverage(pool, op_id) > 0:
        log.info(
            "op_worker: op=%d возобновлена — цель остаётся от первого замаха, "
            "предложенный размер %d не пишем", op_id, int(n))
        return
    await _safe_execute(
        pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2",
        max(0, int(n)), op_id, log_ctx=f"[declare_total op={op_id}]")


async def _own_journal_coverage(pool: "asyncpg.Pool", op_id: int) -> int:
    """Сколько РАЗНЫХ целей эта операция закрыла за ВСЕ свои прогоны.

    Зачем отдельно от `done_items`. Счётчик прогресса в очереди обнуляется на
    каждой новой попытке (`done_items=0` в `_maybe_retry_op` и у всех путей
    возврата в очередь), а `total_items` остаётся от ПЕРВОГО замаха. Поэтому
    операция на 380 целей, которая взяла 203, ушла в повтор и добрала
    остальные 177, закрывалась с `done_items=177` при `total_items=380` — и
    `classify_final` по этому недобору честно, но ошибочно объявляла
    ПОЛНОСТЬЮ выполненную работу «частичной». После этого её же предлагали
    повторить и о ней же присылали эскалацию.

    Журнал обнуления не знает: он пишется по цели и живёт между попытками.
    Считаем РАЗНЫЕ цели и только у ЭТОЙ операции (не по цепочке повторов, в
    отличие от `_journal_counters`): у дочерней операции-повтора свой
    `total_items` — только по упавшим целям родителя, и цели родителя
    раздували бы её покрытие.

    0 — журнала нет (этот исполнитель его не пишет) или чтение не удалось;
    вызывающий тогда остаётся при прежнем поведении.
    """
    try:
        row = await _retrying_fetchrow(
            pool,
            "SELECT count(DISTINCT target) AS n FROM operation_log "
            " WHERE op_id=$1 AND target IS NOT NULL "
            + _obus_reg.REAL_TARGET_SQL +
            "   AND status IN ('ok', 'error')",
            op_id, log_ctx=f"[journal_coverage op={op_id}]")
        return int(row["n"] or 0) if row else 0
    except Exception:
        log_exc_swallow(log, f"op_worker: покрытие журнала op={op_id} не прочитано")
        return 0


async def _announce_op_outcome(
    pool: "asyncpg.Pool", op_id: int, owner_id, op_type: str, params,
    status: str, ok, failed, summary: str = "",
    duration_s: "float | None" = None,
) -> None:
    """Объявить исход операции всем, кроме самой очереди: графики, память, аудит.

    ПОЧЕМУ ОДНА ДВЕРЬ. Этот блок из трёх каналов был скопирован на каждый путь
    завершения отдельно, и каждый новый путь терял его целиком: отмена не
    попадала ни на график, ни в аудит; упавшая операция — тоже; голодание по
    флоту и исчерпанный бюджет живучести закрывались вообще одним UPDATE.
    Чинилось это по одному исходу за раз, и причина у всех была общая — помнить
    три канала при добавлении шестого пути завершения было нечем.

    Теперь каналы перечислены в одном месте, а `tests/test_op_outcome_announced.py`
    требует, чтобы КАЖДАЯ запись терминального статуса в очередь шла рядом с
    вызовом этой функции (или делегировала его тому, кто её зовёт).

    Каналы:
      * `infragram_operations_total` — доля исходов по типу операции; плюс
        `infragram_operation_seconds`, когда длительность известна;
      * событие шины `op_done` — пара к `op_queued` из operation_bus.submit:
        без неё жизненный цикл операции в памяти организма не замыкается;
      * `compliance_engine.record` — подписанный аудит-трейл, который обещает
        единый choke point и ВСЕ операции, а не выборочно.

    Ничего не бросает: каждый канал отдельно, и сбой любого из них не может
    помешать закрытию операции (статус в очереди пишет вызывающий ДО этого).
    """
    try:
        from services import metrics as _m
        _m.inc("infragram_operations_total", {"op_type": op_type, "status": status})
        if duration_s is not None:
            _m.observe("infragram_operation_seconds", float(duration_s),
                       {"op_type": op_type})
    except Exception:
        pass
    try:
        from services.organism import spine
        await spine.emit(pool, owner_id, "op_done", {
            "op_id": op_id, "op_type": op_type, "status": status,
            "ok": ok, "failed": failed, "summary": (summary or "")[:300]})
    except Exception:
        pass
    try:
        from services import compliance_engine
        await compliance_engine.record(
            pool, owner_id, None, op_type, status, op_id=op_id,
            params=params if isinstance(params, dict) else None)
    except Exception:
        pass


async def _finish_cancelled_op(
    pool: "asyncpg.Pool", op_id: int, owner_id: int, op_type: str,
    params: dict, result: dict, duration_s: float, *, project_claimed_at=None,
    orphan_snapshot: tuple | None = None, family_evidence: list[dict] | None = None,
) -> bool:
    """Закрыть отменённую операцию так же полно, как завершённую.

    Отмена — терминальный статус наравне с done/partial/failed, но закрывалась
    она двумя короткими UPDATE и `return`, теряя по дороге всё, что считается
    итогом операции:

      * `result` — владелец видел «Отменено» без единой цифры, хотя до стопа
        часть целей уже отработана. Именно по этой цифре решается, продолжать
        ли и с какого места: для инвайта или рассылки «сколько успело уйти» —
        главный вопрос после отмены.
      * `acct_wait_since` — накопленное ожидание свободного флота не
        сбрасывалось, и повтор этой же операции наследовал старую отметку, по
        которой `_requeue_op_no_accounts` проваливает операцию за «ждёт
        слишком долго».
      * метрика `infragram_operations_total` — отмены не было видно на графике
        вовсе, то есть «владелец всё отменяет» выглядело как тишина.
      * `compliance_engine.record` — аудит-трейл обещает единый choke point и
        ВСЕ операции, а отменённые в него не попадали.
      * событие шины `op_done` — память организма об отмене не узнавала.

    Статус в очереди не воскрешаем: UPDATE трогает строку только если она уже
    'cancelled' (отменил владелец) либо ещё не терминальная (отменил сам
    исполнитель). `finished_at` сохраняем первый — он ближе к моменту отмены.
    """
    result = _normalize_result(result, op_type, duration_s)
    result["status"] = op_status.CANCELLED
    # Результат записи раньше не смотрели вовсе: и «строку закрыл кто-то
    # другой», и «запись не прошла» уходили владельцу как состоявшаяся отмена.
    finish_fence = (" AND owner_id=$3 AND claimed_by=$4 AND started_at=$5 AND status='cancelled'"
                     if project_claimed_at is not None else "")
    finish_args = ((owner_id, _WORKER_ID, project_claimed_at)
                    if project_claimed_at is not None else ())
    witness_sql = ""
    if orphan_snapshot is not None:
        finish_fence = (
            " AND owner_id=$3 AND finished_at=$4"
            " AND started_at IS NOT DISTINCT FROM $5 AND claimed_by IS NOT DISTINCT FROM $6"
            " AND params IS NOT DISTINCT FROM $7::jsonb AND NOT journal_pruned"
            " AND status='cancelled' AND result IS NULL"
        )
        finish_args = (owner_id, *orphan_snapshot)
        if sharded_mode():
            finish_fence += " AND " + _repair_scope_sql("leader", "$8", "$9")
            finish_args += (_WORKER_ID, float(_EXECUTOR_DEAD_S))
        if family_evidence and len(family_evidence) > 1:
            # Lock the witnessed root first so two recoveries of the same family
            # don't cross-lock each other's leaf. No locks survive the UPDATE.
            arg = f"${len(finish_args) + 3}"
            witness_sql = (
                "WITH lockable_root AS MATERIALIZED ("
                f" SELECT id FROM operation_queue WHERE id=({arg}::jsonb->0->>'id')::bigint"
                " AND owner_id=$3 FOR NO KEY UPDATE NOWAIT), "
                "lockable_child AS MATERIALIZED ("
                " SELECT q.id FROM lockable_root r CROSS JOIN operation_queue q"
                " WHERE q.id=$2 AND q.owner_id=$3 AND q.status='cancelled'"
                " AND q.result IS NULL FOR NO KEY UPDATE OF q NOWAIT), "
                "locked_family AS MATERIALIZED ("
                " SELECT q.id FROM operation_queue q JOIN "
                f"jsonb_to_recordset({arg}::jsonb) w(id bigint, params_text text) ON q.id=w.id"
                " JOIN lockable_child c ON TRUE"
                " WHERE q.id<>$2 AND q.owner_id=$3 AND NOT q.journal_pruned "
                " AND NOT (q.dead_letter_receipt_due_at IS NOT NULL AND q.result IS NULL)"
                " AND q.params IS NOT DISTINCT FROM w.params_text::jsonb "
                f" AND q.op_type=${len(finish_args) + 4}"
                " ORDER BY q.id FOR SHARE OF q NOWAIT) "
            )
            finish_fence += (
                " AND EXISTS (SELECT 1 FROM lockable_child)"
                " AND (SELECT count(*) FROM locked_family) = "
                f"jsonb_array_length({arg}::jsonb) - 1"
            )
            finish_args += (json.dumps(family_evidence), op_type)
    if not await _op_closed_by_us(
        pool, op_id,
        witness_sql + "UPDATE operation_queue SET status='cancelled', "
        "finished_at=COALESCE(finished_at, now()), result=$1::jsonb, "
        "acct_wait_since=NULL WHERE id=$2 AND (status='cancelled' OR status NOT IN "
        f"{op_status.sql_terminal_list()})" + finish_fence,
        json.dumps(result, ensure_ascii=False), op_id, *finish_args,
        log_ctx=f"[run_op_cancelled op={op_id}]",
        final_status=op_status.CANCELLED, attempts=1 if witness_sql else 2,
    ):
        return False
    log.info("op_worker: op_id=%d op_type=%s → cancelled in %.1fs (ok=%s failed=%s)",
             op_id, op_type, duration_s, result.get("ok"), result.get("failed"))
    await _announce_op_outcome(
        pool, op_id, owner_id, op_type, params, op_status.CANCELLED,
        result.get("ok"), result.get("failed"), result.get("summary") or "",
        duration_s=duration_s)
    return True


async def _finish_fleet_starved_op(
    pool: "asyncpg.Pool", op_id: int, owner_id: int | None,
    waited_min: int, bot=None, *, current_reason: str = "", health_wait_attempt: tuple | None = None,
) -> None:
    """Закрыть операцию, так и не дождавшуюся свободного флота, — честно.

    Это последний путь завершения, который закрывался одним UPDATE и `return`
    (те же потери уже разобраны у `_finish_cancelled_op` и на пути падения):

      * статус. Писался ровный `failed` независимо от того, что в журнале.
        А попасть сюда можно УЖЕ ПОСЛЕ РАБОТЫ: рассылка берёт 300 целей,
        Telegram назначает часовую паузу, `_defer_op_for_flood` возвращает
        операцию в очередь — и на возобновлении флот оказывается занят. Через
        _ACCT_WAIT_MAX_MIN владелец получал «не запустилась», хотя 300
        приглашений ушло. Статус теперь считает та же классификация, что и на
        остальных путях: взятые цели называются `partial`.
      * `result`. Операция закрывалась с result=NULL, то есть ни бот, ни
        мини-апп не могли показать ни одной цифры — ровно в том случае, когда
        «сколько успело уйти» и есть главный вопрос.
      * метрика. Голодание по флоту не попадало ни на `infragram_operations_total`,
        ни на собственный счётчик: снаружи операции просто «не доезжали».
      * `compliance_engine.record` и событие `op_done`. Аудит-трейл обещает
        единый choke point и ВСЕ операции, а память организма учится на
        исходах; этот исход не видел ни один из них.

    Счётчики берём из журнала целей, а не из `done_items`: он переживает
    возвраты в очередь, а `done_items` на каждом из них обнуляется.
    """
    read_scope = close_scope = ""
    health_args = ()
    if health_wait_attempt is not None:
        if owner_id is None:
            return
        from services.account_health_verdict import NO_DEFERRED_INTENT, NO_SAVED_RECEIPT

        claimed_at, since = health_wait_attempt
        health_args = (owner_id, _WORKER_ID, claimed_at, since)
        exact = (
            " AND owner_id=${owner} AND claimed_by=${worker} AND started_at=${started}"
            " AND acct_wait_since IS NOT DISTINCT FROM ${since}"
            " AND op_type='check_accounts_health' AND status='running'"
        )
        intent = NO_DEFERRED_INTENT + NO_SAVED_RECEIPT
        read_scope = exact.format(owner=2, worker=3, started=4, since=5) + intent
        close_scope = exact.format(owner=5, worker=6, started=7, since=8) + intent
    row = await _safe_fetchrow(
        pool,
        "SELECT op_type, params, done_items, total_items, last_error "
        "FROM operation_queue WHERE id=$1" + read_scope,
        op_id, *health_args, log_ctx=f"[fleet_starved op={op_id}]")
    if health_args and row is None:
        return
    # Строку разбираем через dict и .get: не прочитали её или не доехала
    # колонка — операция всё равно обязана закрыться. Исключение здесь оставило
    # бы её в 'running' до сторожа, то есть ценой диагностики стал бы час
    # фантомного слота параллельности.
    try:
        info = dict(row) if row else {}
    except (TypeError, ValueError):
        info = {}
    op_type = info.get("op_type") or "unknown"
    params = info.get("params")
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except (ValueError, TypeError):
            params = None
    if not isinstance(params, dict):
        params = {}

    if health_args:
        try:
            ok_n, failed_n = await _journal_counters(pool, op_id, recovery_owner_id=owner_id)
        except Exception as exc:
            log.debug("Health wait outcome not confirmed (%s)", type(exc).__name__)
            return
    else:
        ok_n, failed_n = await _journal_counters(pool, op_id)
    status = op_status.classify_final(
        op_status.FAILED, ok=ok_n, failed=failed_n,
        done_items=info.get("done_items"), total_items=info.get("total_items"))
    # ПРИЧИНУ НЕ ВЫДУМЫВАЕМ. Сюда приходит не только занятый флот: исполнитель
    # просит повтор и на ограничение BotFather, и когда не прочитался список
    # уже обработанных целей. Раньше на любой из этих случаев владельцу писали
    # «все аккаунты N мин были заняты другими операциями», и он шёл разгружать
    # очередь вместо настоящей помехи. Теперь берём слова исполнителя, которые
    # запомнил `_requeue_op_no_accounts`, и утверждаем от себя только то, что
    # знаем точно: сколько ждали и чем кончилось.
    _latest = str(current_reason or "").strip()[:300]
    _last = str(info.get("last_error") or "").strip()[:300]
    # Дефолт — про ЭТОТ путь (ожидание свободных аккаунтов), а не выдуманная
    # причина: если исполнитель ничего не сообщил, владелец всё равно должен
    # понимать, что операция ждала флот.
    _held = _latest or _last or "причину ожидания не удалось подтвердить"
    phase = "продолжить" if ok_n else "начать"
    reason = f"Не удалось {phase} работу за {waited_min} мин: {_held}"
    summary = (
        f"⚠️ Успело {ok_n}, остальные цели не дождались своей очереди "
        f"за {waited_min} мин: {_held}"
        if ok_n else
        f"❌ Не запустилась: {waited_min} мин не удавалось начать — {_held}"
    )
    result = _normalize_result(
        {"status": status, "ok": ok_n, "failed": failed_n,
         "reason": reason, "summary": summary},
        op_type, 0.0)
    # Ноль строк = операция уже терминальна, и почти всегда это отмена
    # владельцем, пока она стояла в очереди. Отмену не переписываем и о провале
    # не докладываем: иначе владелец получает «❌» на то, что сам остановил.
    # Разбор исходов записи — в общей двери.
    if not await _op_closed_by_us(
        pool, op_id,
        # Страж терминального — ПОСЛЕ `close_scope`: scope — лишние AND, и
        # храповик видит защиту только когда `status NOT IN (…)` самая поздняя
        # AND-клауза этого литерала.
        "UPDATE operation_queue SET status=$3, finished_at=now(), error_msg=$2, "
        "result=$4::jsonb, acct_wait_since=NULL WHERE id=$1"
        + close_scope
        + f" AND status NOT IN {op_status.sql_terminal_list()}",
        op_id, reason, status, json.dumps(result, ensure_ascii=False), *health_args,
        log_ctx=f"[fleet_starved_fail op={op_id}]",
        final_status=status,
    ):
        return
    log.warning(
        "op_worker: op=%d op_type=%s → %s: ожидание завершилось через %d мин (ok=%d failed=%d)",
        op_id, op_type, status, waited_min, ok_n, failed_n)
    _reliability_metric("infragram_op_fleet_starved_total", op_type=op_type)
    await _announce_op_outcome(
        pool, op_id, owner_id, op_type, params, status, ok_n, failed_n, summary)
    # Этот исход НЕ проходит через общий блок уведомлений в _run_op_task (он
    # ниже по коду, а путь делает return), поэтому раньше операция владельца
    # умирала молча: он видел «ожидает», потом ничего.
    from html import escape as _escape_wait_reason

    await _notify_owner_about_op(
        pool, bot, owner_id,
        (f"⚠️ <b>Операция #{op_id}</b> остановлена: {ok_n} целей уже "
         f"отработано, остальные {waited_min} мин не могли начать.\n\n"
         f"Последняя причина ожидания: {_escape_wait_reason(_held)}. "
         f"Проверьте журнал перед повторным запуском."
         if ok_n else
         f"❌ <b>Операция #{op_id}</b>: за {waited_min} мин не удалось начать работу. "
         f"Последняя причина ожидания: {_escape_wait_reason(_held)}."),
        dedup_key=f"no-accounts:{op_id}", op_id=op_id,
    )


async def _defer_op_for_flood(
    pool: "asyncpg.Pool", op_id: int, wait_s: int, reason: str = "",
    bot=None, owner_id: int | None = None, cause: str = "flood",
) -> None:
    """Отложить операцию до конца длинной флуд-паузы, освободив слот и флот.

    `cause` != "flood" — паузу назначил не Telegram, а наш собственный лимит
    (например, суточный потолок ЛС): механика та же, но владельцу пишется
    настоящая причина из `reason`, а не «Telegram попросил паузу».

    Отдельно от _requeue_op_no_accounts: там отсчитывается _ACCT_WAIT_MAX_MIN от
    СОЗДАНИЯ операции и по его истечении операция проваливается. Для ожидания
    свободных аккаунтов это верно, а для флуда — нет: пауза назначена Telegram,
    ждать её штатно, и провалить операцию за то, что Telegram попросил подождать
    час, было бы наказанием за соблюдение правил платформы.

    done_items сбрасывается, как и на прочих путях возврата в очередь: прогресс
    пересчитается при возобновлении (исполнитель пропустит уже взятые цели по
    operation_log и снова их засчитает). Без сброса счётчик копился бы поверх
    прошлого прогона — класс «done > total».
    """
    delay = max(1, int(wait_s))
    _res = await _retrying_execute(
        pool,
        "UPDATE operation_queue SET status='pending', started_at=NULL, done_items=0, "
        # Часы ожидания флота снимаем: пауза назначена Telegram, а не дефицитом
        # аккаунтов. Без этого операция, однажды подождавшая флот, после часовой
        # флуд-паузы закрывалась текстом «не дождались свободных аккаунтов за
        # 65 мин» — ровно то наказание за соблюдение правил платформы, которого
        # этот путь и должен избегать.
        "acct_wait_since=NULL, "
        "last_error=$3, scheduled_for = now() + make_interval(secs => $2) WHERE id=$1"
        f" AND status NOT IN {op_status.sql_terminal_list()}",
        op_id, float(delay), (reason or "")[:300],
        log_ctx=f"[defer_flood op={op_id}]",
        where="defer_flood",
        lost="отсрочка флуд-паузы потеряна — операция осталась в 'running'",
    )
    if str(_res or "").strip() == "ERROR":
        # Запись не прошла и со второго раза: операция осталась 'running' и
        # держит слот до сторожа зависших. Отсрочки НЕ случилось — значит ни
        # счётчика отсрочек (он считает факты, иначе по графику не судить о
        # системе), ни успокаивающего сообщения владельцу о том, что операция
        # продолжится сама в назначенный срок. Потеря уже громкая: дверь
        # решений написала log.error и подняла счётчик потерь.
        return
    log.warning(
        "op_worker: op=%d отложена на %dс из-за длинной флуд-паузы — слот и аккаунты освобождены",
        op_id, delay,
    )
    _reliability_metric("infragram_op_flood_defers_total")
    # Пауза в часы (PeerFlood откладывает на 48) без объяснения выглядит как
    # зависшая операция: в очереди «ожидает» и никаких причин. Молчание здесь
    # обходится дороже сообщения — владелец начинает отменять и запускать
    # заново, добирая новых ограничений.
    if delay >= _DEFER_NOTIFY_MIN_S:
        _hours, _mins = divmod(delay // 60, 60)
        _when = f"{_hours} ч {_mins} мин" if _hours else f"{_mins} мин"
        if cause != "flood":
            import html as _html
            _text = (f"⏸ <b>Операция #{op_id}</b> отложена на {_when}."
                     + (f"\n\n{_html.escape(reason[:300])}" if reason else "")
                     + "\n\nОна продолжится сама, отменять и запускать заново "
                       "не нужно.")
        else:
            _text = (f"⏸ <b>Операция #{op_id}</b> отложена на {_when}: Telegram попросил "
                     f"паузу.\n\nОна продолжится сама, отменять и запускать заново не "
                     f"нужно — повторный запуск только добавит ограничений."
                     + (f"\n\n<i>{reason[:200]}</i>" if reason else ""))
        await _notify_owner_about_op(
            pool, bot, owner_id, _text,
            dedup_key=f"flood-defer:{op_id}", op_id=op_id,
        )


async def _resume_op_over_ceiling(
    pool: "asyncpg.Pool", op_id: int, *, bot=None, owner_id: int | None = None,
    done_so_far: int = 0, total_items: int = 0,
) -> None:
    """Вернуть в очередь ЗДОРОВУЮ операцию, не уложившуюся в потолок прогона.

    Тот же механизм, что и у флуд-отсрочки (status='pending', слот и флот
    освобождаются, done_items сбрасывается — прогресс пересчитается при
    возобновлении по operation_log, исполнитель пропустит уже взятые цели),
    но причина другая: не пауза Telegram, а честная длинная работа, которая не
    укладывается в один прогон. Поэтому и статус остаётся рабочим, и операция
    НЕ помечается ошибкой — для владельца это «продолжается», а не «упала».
    """
    delay = _OP_CEILING_RESUME_DELAY_S
    _res = await _retrying_execute(
        pool,
        "UPDATE operation_queue SET status='pending', started_at=NULL, done_items=0, "
        "acct_wait_since=NULL, last_error=$3, "
        "scheduled_for = now() + make_interval(secs => $2) WHERE id=$1"
        f" AND status NOT IN {op_status.sql_terminal_list()}",
        op_id, float(delay),
        "Длинная операция продолжается со следующего прогона (потолок времени)",
        log_ctx=f"[ceiling_resume op={op_id}]",
        where="ceiling_resume",
        lost="продолжение после потолка прогона потеряно — операция осталась в 'running'",
    )
    if str(_res or "").strip() == "ERROR":
        # Та же причина, что в `_defer_op_for_flood`: продолжения не случилось,
        # операция осталась 'running'. Считать его состоявшимся и обещать
        # владельцу «продолжится с того же места» значило бы рассказать о
        # работе, которой не будет до сторожа зависших.
        return
    log.info(
        "op_worker: op=%d достигла потолка прогона на здоровом прогрессе "
        "(%d/%d) — возвращена в очередь, продолжит с того же места",
        op_id, done_so_far, total_items,
    )
    _reliability_metric("infragram_op_ceiling_resumes_total")
    _progress = ""
    if total_items > 0:
        _progress = f" ({done_so_far}/{total_items})"
    await _notify_owner_about_op(
        pool, bot, owner_id,
        f"⏳ <b>Операция #{op_id}</b>{_progress} идёт дольше одного прогона и "
        f"продолжится автоматически с того же места.\n\nЭто не ошибка: большой "
        f"рассылке/набору положено идти часами на безопасном темпе. Отменять и "
        f"запускать заново не нужно — повтор только сбил бы прогресс.",
        dedup_key=f"ceiling-resume:{op_id}", op_id=op_id,
    )


# ── Адаптивный темп по времени суток + ML ─────────────────────────────────────
# Расчёт адаптивной задержки вынесен в services/op_pacing.py (распил монолита).
# Импортируем обратно, чтобы op_worker.get_adaptive_delay / get_adaptive_batch_delay
# и таблицы множителей остались доступны как раньше (контракт не изменился).
from services.op_pacing import (  # noqa: E402,F401
    _HOUR_MULTIPLIER,
    _DAY_MULTIPLIER,
    get_adaptive_delay,
    get_adaptive_batch_delay,
)


async def reset_stale_in_operation(pool: "asyncpg.Pool") -> None:
    """Освободить ЗАЛИПШИЕ in_operation при старте — не трогая живые аренды.

    Раньше здесь был безусловный сброс всех флагов. С одной репликой это верно
    («прошлый процесс — это я»), но со второй репликой рестарт одного контейнера
    снимал защиту с сессий, которые прямо сейчас держит другой: обе реплики
    считали аккаунт свободным и открывали одну сессию дважды.

    Теперь освобождаем только то, за что никто живой не отвечает:
      • аренда истекла (процесс умер, продлевать некому);
      • аренды нет вовсе (legacy-строки до миграции v179);
      • аренда наша собственная (мы и есть перезапустившийся процесс).
    """
    try:
        res = await pool.execute(
            """UPDATE tg_accounts
                  SET in_operation   = FALSE,
                      op_lease_until = NULL,
                      op_lease_owner = NULL
                WHERE in_operation = TRUE
                  AND (op_lease_until IS NULL
                       OR op_lease_until < now()
                       OR op_lease_owner = $1)""",
            _WORKER_ID,
        )
        log.info("op_worker: освобождены залипшие аккаунты (%s); живые аренды сохранены", res)
    except Exception as e:
        log.warning("op_worker: failed to clear stale in_operation: %s", e)


def _fire_db_flag(acc_ids: list[int], value: bool) -> None:
    """Fire-and-forget DB update for in_operation flag (best-effort)."""
    if not _db_pool or not acc_ids:
        return
    try:
        # spawn держит strong-ссылку (класс 14): иначе GC мог бы собрать апдейт
        # флага in_operation до записи → рассинхрон изоляции/координации аккаунтов.
        # Нет running loop (sync-контекст) → spawn вернёт None, флаг просто пропущен.
        from services.bg_tasks import spawn
        spawn(_do_db_flag(acc_ids, value))
    except Exception as e:
        log.warning("op_worker: _fire_db_flag spawn failed: %s", e)


async def _do_db_flag(acc_ids: list[int], value: bool) -> None:
    if not _db_pool:
        return
    try:
        await _db_pool.execute(
            "UPDATE tg_accounts SET in_operation=$1 WHERE id = ANY($2::int[])",
            value, acc_ids,
        )
    except Exception as e:
        log.debug("op_worker: db flag update failed: %s", e)


# mark_accounts_in_use() УДАЛЁН намеренно (сторожит
# tests/test_session_concurrency_safety.py). Он помечал аккаунты занятыми
# БЕЗУСЛОВНО — заявлял «эти сессии мои», не спрашивая арбитра, — и поэтому
# пропускал в работу аккаунт, уже занятый другой операцией или репликой
# (вторая сессия на одном auth-key → AUTH_KEY_DUPLICATED, смерть сессии).
# Все его вызовы переведены на отказной try_claim_account(s). Не возвращать:
# нужна занятость — берите захват и честно обрабатывайте отказ.


async def release_accounts(acc_ids: list[int]) -> None:
    """Release accounts after operation completes.

    Updates both in-memory registry and database in_operation flag.

    Args:
        acc_ids: List of account IDs to release.
    """
    op_id = _current_op.get()
    if shared_ops_mode() and op_id is not None:
        # Отпускаем только СВОЮ долю: аккаунт, на котором ещё работает другая
        # операция, не освобождается и не теряет аренду.
        freed: list[int] = []
        async with _accounts_lock:
            mine = _operation_account_locks.get(op_id, set())
            for aid in (int(a) for a in acc_ids):
                if aid in mine:
                    mine.discard(aid)
                    if _drop_share_locked(aid):
                        freed.append(aid)
                elif _op_shares.get(aid, 0) <= 0 and _discard_confirmed_holder_locked(aid):
                    freed.append(aid)
            if not mine:
                _operation_account_locks.pop(op_id, None)
            _guard_daily_admission_during_release_locked(freed)
        await _finish_daily_guarded_release(freed)
        return
    confirmed_freed = []
    watched = {}
    background_receipts = {}
    async with _accounts_lock:
        watch_pool, watch_generation = _db_pool, _db_pool_generation
        for aid in (int(a) for a in acc_ids):
            local_background = op_id is None and _held_by_background_locked(aid)
            if not _discard_confirmed_holder_locked(aid):
                continue
            if local_background and watch_pool is not None:
                receipt = asyncio.get_running_loop().create_future()
                background_receipts[aid] = _background_release_receipts[aid] = receipt
            if local_background and aid in _quick_health_release_waiters:
                watched[aid] = _quick_health_release_waiters.pop(aid)
            confirmed_freed.append(aid)
            _op_shares.pop(aid, None)
            for locked_acc_ids in _operation_account_locks.values():
                locked_acc_ids.discard(aid)
        _guard_daily_admission_during_release_locked(confirmed_freed)
    released: set[int] = set()
    try:
        if not watched:
            if await _finish_daily_guarded_release(confirmed_freed):
                released.update(confirmed_freed)
            return
        # A successful generic UPDATE does not prove it matched every requested
        # row. The health observer gets only the exact IDs this old pool released.
        witnessed_ids: set[int] | None = None
        try:
            if watch_pool is not None:
                witnessed_ids = await _db_release_witnessed_background(watch_pool, confirmed_freed)
                released.update(witnessed_ids or ())
        finally:
            _settle_guarded_release(confirmed_freed, set(confirmed_freed) if witnessed_ids is not None else set())
            for aid, futures in watched.items():
                for future in futures:
                    if not future.done():
                        future.set_result(aid in released and _db_pool_generation is watch_generation)
    finally:
        for aid, receipt in background_receipts.items():
            if _background_release_receipts.get(aid) is receipt:
                del _background_release_receipts[aid]
            receipt.set_result(aid in released and _db_pool_generation is watch_generation)


async def accounts_busy_now(acc_ids: list[int]) -> set[int]:
    """Какие из этих аккаунтов прямо сейчас ведёт живая работа ЭТОГО процесса.

    Единственная дверь к вопросу «занят ли аккаунт сейчас» снаружи op_worker.
    Нужна, потому что правда о занятости живёт в двух местах: аренда в БД
    (видна другим процессам) и `_accounts_in_use` в памяти (этот процесс, в
    том числе прогрев/призрак/пре-флайт). Спрашивать множество напрямую
    нельзя: оно живёт под `_accounts_lock`.

    Повод завести: «Поднять флот» в мини-аппе снимало операционные блокировки
    со ВСЕХ аккаунтов владельца, включая те, которыми в эту секунду работает
    операция, — и сессию сразу же законно забирал второй исполнитель.
    """
    if not acc_ids:
        return set()
    async with _accounts_lock:
        return {int(a) for a in acc_ids if int(a) in _accounts_in_use}


# ── Спрос операций на аккаунты, которые держит фоновый цикл ─────────────────
#
# Жалоба владельца (06.12.2026, операция #987 «Global Presence — каналы»):
# «операции падают с „Все аккаунты заняты другой операцией“, хотя флот свободен
# и лишь на постоянном пассивном прогреве». Так и было: прогрев берёт аккаунт
# через тот же арбитр, что и операции, и держит его ВЕСЬ дневной прогон —
# десятки действий с паузами 30–90 с, а иногда и 5–30 минут сна, во время
# которого сессия ничего не делает. Исполнители с отказным захватом
# (`try_claim_accounts`: Global Presence и ещё полтора десятка) не ждали ни
# секунды: прогрев держит — значит «все заняты», возврат в очередь, и через
# 20 минут таких кругов операция падала. Прогрев при этом операции не уступал
# никогда: его проверка «уступить рабочей задаче» знала только две операции.
#
# Теперь операция, которой отказали, ОСТАВЛЯЕТ СПРОС на эти аккаунты, а
# фоновый прогрев спрашивает его перед захватом и в каждой паузе между
# действиями и уступает сессию. Сама операция, не получив ничего, ждёт
# (до _BG_HOLD_WAIT_S), пока фоновые держатели этого процесса отпустят.
# Спрос живёт недолго и обновляется на каждой попытке операции, поэтому
# брошенная операция прогрев не блокирует.
_OP_DEMAND_TTL_S = 180.0
_op_account_demand: dict[int, float] = {}


def _note_op_demand(acc_ids) -> None:
    """Запомнить, что операции нужны эти аккаунты (TTL _OP_DEMAND_TTL_S)."""
    until = time.monotonic() + _OP_DEMAND_TTL_S
    for aid in acc_ids:
        _op_account_demand[int(aid)] = until


def _drop_op_demand(acc_ids) -> None:
    for aid in acc_ids:
        _op_account_demand.pop(int(aid), None)


def account_wanted_by_operation(acc_id: int) -> bool:
    """Ждёт ли этот аккаунт операция — фоновому циклу пора уступить сессию.

    Синхронно и без БД: зовётся из пауз прогрева раз в несколько секунд.
    """
    try:
        aid = int(acc_id)
    except (TypeError, ValueError):
        return False
    until = _op_account_demand.get(aid)
    if until is None:
        return False
    if until < time.monotonic():
        _op_account_demand.pop(aid, None)
        return False
    return True


async def _confirm_waited_account_lease(
    pool, op_id, ids, *, joining=(), health_deadline=None, health_generation=None, expected_generation=None,
):
    """Revalidate owner intent before the already-waiting attempt reserves a session."""
    attempt = _current_dispatch_attempt.get()
    if (op_id is None or (attempt is not None and attempt[0] != op_id)
            or (expected_generation is not None and expected_generation is not _db_pool_generation)):
        return None
    condition = ""
    args = (op_id,)
    if attempt is not None:
        condition = " AND owner_id=$2 AND claimed_by=$3 AND started_at=$4"
        args = attempt
    if health_deadline is not None:
        if (attempt is None or pool is not _db_pool or health_generation is not _db_pool_generation
                or time.monotonic() >= health_deadline):
            return None
        condition += " AND op_type='check_accounts_health'"
    async with pool.acquire() as conn, conn.transaction():
        # Owner writes serialize on this row. Keep the lock through the lease
        # transaction, but never do Telegram work while the row is locked.
        quick_columns = ", params AS quick_params" if health_deadline is not None else ""
        row = await conn.fetchrow(
            "SELECT params->'stopped_account_ids' AS stopped" + quick_columns + " FROM operation_queue "
            "WHERE id=$1 AND status='running' " + condition
            + " AND pause_requested IS NOT TRUE AND requires_approval IS NOT TRUE"
            " AND (scheduled_for IS NULL OR scheduled_for <= now())"
            " AND COALESCE(params->>'restart_pass','false')='false' FOR SHARE",
            *args,
        )
        if row is None:
            return None
        stopped = set(_as_id_list(row["stopped"]))
        # Stop-all writes the IDs before the separate whole-operation cancel.
        # A deferred share join has no DB account UPDATE, but is still admission.
        if stopped.intersection(ids) or stopped.intersection(joining):
            return None
        if health_deadline is not None:
            from services.operation_bus import is_ordinary_quick_owner_health
            params = row["quick_params"]
            if isinstance(params, str):
                try:
                    params = json.loads(params)
                except (TypeError, ValueError):
                    return None
            if (not isinstance(params, dict) or not is_ordinary_quick_owner_health(params)
                    or not set(ids).issubset(params["account_ids"])):
                return None
            # Only a fully cleared row qualifies for this optional handoff.
            # The ordinary claim can renew an old same-worker lease; this
            # path must not do so after a different or unconfirmed release.
            rows = await conn.fetch(
                "SELECT id FROM tg_accounts WHERE id=ANY($1::int[]) AND owner_id=$2 "
                "AND in_operation IS FALSE AND op_lease_owner IS NULL "
                "AND op_lease_until IS NULL ORDER BY id FOR NO KEY UPDATE",
                ids, attempt[1],
            )
            ids = [row["id"] for row in rows]
            if (pool is not _db_pool or health_generation is not _db_pool_generation
                    or time.monotonic() >= health_deadline):
                return None
        if expected_generation is not None and expected_generation is not _db_pool_generation:
            return None
        granted = await _db_claim(ids, confirmation_pool=conn)
        if expected_generation is not None and expected_generation is not _db_pool_generation:
            # The transaction still owns the update; roll it back rather than
            # making an old attempt's reservation visible after a rebind.
            raise RuntimeError("Lease pool changed during admission")
        return granted


async def _claim_with_provisional(
    pool, ids: list[int], *, op_id: int | None = None, cap: int | None = None,
    shared: bool = False, after_background_wait: bool = False, health_deadline: float | None = None,
    health_generation=None, expected_generation=None,
) -> list[int]:
    """Confirm the existing DB reservation before a local marker can be renewed.

    An abandoned reservation is never opened or renewed. If its transaction
    might have committed, the existing reaper waits for a DB observation and
    never shortens, forcibly releases, or transfers a current reservation.
    """
    ids = list(dict.fromkeys(ids))

    def confirmed_locked(granted, joinable):
        # Joins must still be eligible after waiting for database admission.
        joined = {a for a in joinable if _shareable_locked(a, op_id)}
        confirmed = granted | joined
        if op_id is not None and confirmed:
            _operation_account_locks.setdefault(op_id, set()).update(confirmed)
        if shared:
            for aid in granted:
                _op_shares[aid] = 1
            for aid in joined:
                _op_shares[aid] += 1
        if joined:
            _reliability_metric("infragram_op_shared_account_joins_total", len(joined))
        return [a for a in ids if a in confirmed]

    # Maintenance and capacity are not evidence of an occupied account.
    # Nothing belongs to this attempt while it waits, so cancellation is safe.
    # The background handoff and the local admission queue both yield
    # control. Reuse the same durable dispatch fence for either kind of wait.
    waited = after_background_wait
    fence_op_id = op_id if op_id is not None else _current_op.get()
    def stale_pool():
        return (pool is not _db_pool or
                (expected_generation is not None and expected_generation is not _db_pool_generation))
    while True:
        async with _daily_lease_snapshot_gate:
            async with _accounts_lock:
                if (stale_pool() or _shutting_down
                        or (health_deadline is not None and (health_generation is not _db_pool_generation
                                                             or time.monotonic() >= health_deadline))):
                    return []
                local = [a for a in ids
                         if a not in _accounts_in_use and a not in _daily_releases_in_flight
                         and (health_deadline is None or (
                             a not in _daily_uncertain_releases and not _daily_uncertain_release_overflow
                         ))]
                if cap is not None:
                    local = local[:max(0, cap)]
                joinable = [a for a in ids
                            if shared and health_deadline is None and _shareable_locked(a, op_id)]
                if not local and not (waited and joinable):
                    return confirmed_locked(set(), joinable)
                pending = len(_daily_provisional_leases)
                # An existing operation keeps its full requested batch. A
                # batch bigger than the local budget runs alone in this
                # admission phase; it does not change execution concurrency.
                budget = _MAX_EXCLUSIVE_PROVISIONALS
                if op_id is not None:
                    budget = max(budget, len(local))
                if pending + len(local) <= budget:
                    request = (
                        _confirm_waited_account_lease(
                            pool, fence_op_id, local, joining=joinable,
                            **({"expected_generation": expected_generation} if expected_generation is not None else {}),
                            **({"health_deadline": health_deadline, "health_generation": health_generation}
                               if health_deadline is not None else {}),
                        ) if waited else _db_claim(local, confirmation_pool=pool)
                    )
                    ticket = _DailyProvisionalLease(
                        asyncio.create_task(request), exclusive_pool=pool,
                    )
                    _accounts_in_use.update(local)
                    _daily_provisional_leases.update(dict.fromkeys(local, ticket))
                    break
                if op_id is None:
                    return []
        # Do not hold either lock while a different claim settles or the
        # existing reaper checks an abandoned claim.
        waited = True
        await asyncio.sleep(_PROVISIONAL_CAPACITY_POLL_S)
    try:
        outcome = await asyncio.shield(ticket.task)
        granted = set(outcome or ())
        async with _accounts_lock:
            if (ticket.abandoned or stale_pool() or _shutting_down
                    or (health_deadline is not None and (health_generation is not _db_pool_generation
                                                             or time.monotonic() >= health_deadline))):
                ticket.abandoned = True
                return []
            if any(_daily_provisional_leases.get(a) is not ticket for a in local):
                ticket.abandoned = True
                return []
            for aid in local:
                _daily_provisional_leases.pop(aid)
                if aid not in granted:
                    _accounts_in_use.discard(aid)
            if outcome is None:
                return []
            return confirmed_locked(granted.intersection(local), joinable)
    except asyncio.CancelledError:
        ticket.abandoned = True
        raise
    except Exception as exc:
        ticket.abandoned = True
        log.warning("Exclusive reservation not confirmed (%s)", type(exc).__name__)
        return []


async def try_claim_accounts(acc_ids: list[int], *, bg_wait_s: float | None = None) -> list[int]:
    """Захват под живые сессии; операция, не получившая НИЧЕГО, ждёт фон.

    Вне операции (прогрев, призрак, монитор) — ровно `_try_claim_accounts_now`.
    В операции отказанные аккаунты становятся спросом (см. выше), и если не
    выдано ни одного, а кого-то держит фоновый цикл этого процесса, — ждём до
    _BG_HOLD_WAIT_S (или bg_wait_s), пока он уступит. Частичный захват
    возвращается сразу, как и раньше: исполнители умеют работать с тем, что дали.
    """
    ids = [int(a) for a in acc_ids]
    granted = await _try_claim_accounts_now(ids)
    if _current_op.get() is None:
        return granted
    _drop_op_demand(granted)
    missing = [a for a in ids if a not in set(granted)]
    if not missing:
        return granted
    _note_op_demand(missing)
    if granted:
        return granted
    return await claim_background_held(missing, wait_s=bg_wait_s)


async def claim_background_held(acc_ids: list[int], wait_s: float | None = None) -> list[int]:
    """Дождаться и захватить аккаунты, которые держат ФОНОВЫЕ циклы процесса.

    Только для операции (спрос пишется на её имя). Ждём, пока среди
    `acc_ids` есть удерживаемые фоном и не вышел срок; аккаунты, которые
    держит другая операция или реплика, не ждём — их удержание длинное.
    Возвращает захваченные за время ожидания.
    """
    pending = [int(a) for a in acc_ids]
    got: list[int] = []
    if not pending or _current_op.get() is None:
        return got
    deadline = time.monotonic() + (_BG_HOLD_WAIT_S if wait_s is None else float(wait_s))
    # Observe the release receipt only on a single-account request. A batch
    # keeps its existing policy and must not hold a new partial lease while
    # waiting for a different release the caller has not seen.
    direct_id = pending[0] if len(pending) == 1 else None
    receipt = None
    generation = _db_pool_generation
    while pending:
        if time.monotonic() >= deadline:
            break
        async with _accounts_lock:
            if receipt is None and direct_id is not None:
                receipt = _background_release_receipts.get(direct_id)
            waiting = [a for a in pending if _held_by_background_locked(a)]
        if receipt is not None:
            if _db_pool_generation is not generation or _shutting_down:
                break
            if not receipt.done():
                await asyncio.sleep(_BG_HOLD_POLL_S)
                continue
            if receipt.result():
                got = await _try_claim_accounts_now(
                    pending, after_background_wait=True, expected_generation=generation,
                )
                _drop_op_demand(got)
            break
        if waiting:
            _note_op_demand(waiting)
            await asyncio.sleep(_BG_HOLD_POLL_S)
            more = await _try_claim_accounts_now(waiting, after_background_wait=True)
        else:
            # A local background holder may have completed before this poll.
            more = await _try_claim_accounts_now(pending, after_background_wait=True)
        if more:
            _drop_op_demand(more)
            got.extend(more)
            pending = [a for a in pending if a not in set(more)]
        elif not waiting:
            # Ничем фон не держит и забрать не вышло — это уже чужая аренда.
            break
    if got:
        log.info("op=%s: дождался %d аккаунтов, которые уступил фоновый прогрев",
                 _current_op.get(), len(got))
    return got


async def _try_claim_accounts_now(
    acc_ids: list[int], *, after_background_wait: bool = False,
    expected_generation=None,
) -> list[int]:
    """Атомарно захватить СВОБОДНЫЕ аккаунты из списка под живые сессии.

    Возвращает подмножество реально захваченных id (те, что были свободны).
    Проверка занятости и захват — под одним `_accounts_lock`, поэтому между ними
    op_worker/другой цикл не может вклиниться (устранён TOCTOU проверки-затем-
    пометки). Единый арбитр `_accounts_in_use` для ВСЕХ живых сессий (операции +
    прогрев + призрак + пре-флайт) — одна auth-key сессия НИКОГДА не коннектится
    из двух мест (защита от AUTH_KEY_DUPLICATED).

    Освобождать через release_accounts(claimed) в finally у вызывающего.

    Два уровня: локальный фильтр (быстро отсекает своё) и аренда в БД
    (единственный арбитр, видимый другим репликам). Если БД дала меньше, чем
    отфильтровал локальный уровень — лишнее возвращаем обратно, иначе аккаунт
    остался бы «занят» в памяти навсегда, не будучи занятым на деле.
    """
    ids = [int(a) for a in acc_ids]
    op_id = _current_op.get()
    # Снятые владельцем с этой операции аккаунты не выдаём (см.
    # operation_bus.stop_accounts). Вне задачи операции op_id нет — фильтра тоже.
    _stopped = await _owner_stopped_accounts(op_id)
    if expected_generation is not None and _db_pool_generation is not expected_generation:
        return []
    if _stopped:
        ids = [a for a in ids if a not in _stopped]
        if not ids:
            return []
    generation_scope = {"expected_generation": expected_generation} if expected_generation is not None else {}
    if shared_ops_mode() and op_id is not None:
        return await _claim_shared(op_id, ids, after_background_wait=after_background_wait, **generation_scope)
    if _db_pool is not None:
        return await _claim_with_provisional(
            _db_pool, ids, after_background_wait=after_background_wait, **generation_scope,
        )
    # Lightweight deployments/tests without a lease pool keep their old path.
    async with _accounts_lock:
        local = [a for a in ids if a not in _accounts_in_use]
        _accounts_in_use.update(local)          # предварительный захват
    if not local:
        return []
    granted = await _db_claim(local)
    if len(granted) != len(local):
        lost = set(local) - set(granted)
        async with _accounts_lock:
            _accounts_in_use.difference_update(lost - _daily_provisional_leases.keys())
    return granted


async def try_claim_account(acc_id: int) -> bool:
    """Атомарно захватить ОДИН аккаунт под живую фоновую сессию (ghost/warmup).

    True — аккаунт был свободен и теперь захвачен; False — уже занят операцией
    или другим циклом. Тонкая обёртка над try_claim_accounts (см. её докстринг:
    единый арбитр + защита от AUTH_KEY_DUPLICATED). Освобождать через
    release_accounts([acc_id]) в finally у вызывающего.
    """
    claimed = await try_claim_accounts([int(acc_id)])
    return bool(claimed)


async def claim_account_for_op(op_id: int, acc_id: int) -> bool:
    """Лениво захватить ОДИН аккаунт ПОД ОПЕРАЦИЮ и привязать к её уборке.

    Для read-only проверок, подключающих наблюдателей по мере нужды: вместо
    захвата всего флота заранее (и его простоя на всю длительность проверки)
    держим только реально используемые сессии, а остальной флот остаётся
    свободным для действий (strike/жалобы иначе берут один аккаунт из всего
    флота — проверка на 25 минут забрала остальные). Арбитр тот же
    (try_claim_accounts → _db_claim), поэтому одна сессия не уходит двум
    операциям (защита от AUTH_KEY_DUPLICATED сохраняется). Привязка к
    _operation_account_locks[op_id] — чтобы освобождение шло той же дверью, что
    у пакетного захвата: release_operation_accounts(op_id) в finally _run_op_task.
    """
    claimed = await try_claim_accounts([int(acc_id)])
    if not claimed:
        return False
    async with _accounts_lock:
        _operation_account_locks.setdefault(op_id, set()).add(int(acc_id))
    return True


async def release_operation_accounts(op_id: int) -> None:
    """Release every account claimed by an operation after executor errors.

    Args:
        op_id: Operation ID whose accounts to release.
    """
    freed: list[int] = []
    async with _accounts_lock:
        acc_ids = _operation_account_locks.pop(op_id, set())
        for aid in acc_ids:
            if _op_shares.get(aid, 0) > 0:
                # Доля операции: аккаунт свободен, только если она последняя.
                if _drop_share_locked(aid):
                    freed.append(aid)
                continue
            if _discard_confirmed_holder_locked(aid):
                freed.append(aid)
        _guard_daily_admission_during_release_locked(freed)
    await _finish_daily_guarded_release(freed)


async def _claim_shared(
    op_id: int, ids: list[int], *, after_background_wait: bool = False, expected_generation=None,
) -> list[int]:
    """Захват под операцию в режиме совместной работы (см. _op_shares).

    Свободный аккаунт берётся как раньше (локально + аренда в БД) и становится
    «операционным» с одной долей. Аккаунт, который уже держат ДРУГИЕ операции
    этого процесса, получает ещё одну долю без похода в БД: аренда уже наша и
    продлевается heartbeat'ом. Аккаунт фонового цикла и свой же аккаунт
    повторно не берутся — ровно как без флага.
    """
    if _db_pool is not None:
        return await _claim_with_provisional(
            _db_pool, ids, op_id=op_id, shared=True,
            after_background_wait=after_background_wait,
            **({"expected_generation": expected_generation} if expected_generation is not None else {}),
        )
    fresh: list[int] = []
    joined: list[int] = []
    async with _accounts_lock:
        for aid in ids:
            if aid not in _accounts_in_use:
                fresh.append(aid)
                _accounts_in_use.add(aid)
            elif _shareable_locked(aid, op_id):
                _op_shares[aid] = _op_shares.get(aid, 0) + 1
                joined.append(aid)
        held = _operation_account_locks.setdefault(op_id, set())
        held.update(fresh)
        held.update(joined)
        for aid in fresh:
            _op_shares[aid] = 1
    granted = set(await _db_claim(fresh)) if fresh else set()
    lost = [a for a in fresh if a not in granted]
    if lost:
        async with _accounts_lock:
            held = _operation_account_locks.get(op_id, set())
            for aid in lost:
                if aid not in _daily_provisional_leases:
                    _accounts_in_use.discard(aid)
                _op_shares.pop(aid, None)
                held.discard(aid)
            if not held:
                _operation_account_locks.pop(op_id, None)
    if joined:
        _reliability_metric("infragram_op_shared_account_joins_total", len(joined))
    return [a for a in ids if a in granted or a in joined]


# ── Захват флота под операцию ────────────────────────────────────────────────
#
# Жалоба владельца (23.11.2026): «массовая операция захватывает несколько
# аккаунтов флота, а работает лишь один/несколько». Причин было три, и все три
# жили здесь, в общей двери захвата, через которую идут ~30 исполнителей:
#
#   1. Честная доля резала ЯВНЫЙ выбор, хотя делить было не с кем. Делитель
#      считал ВСЕ живые операции владельца, в том числе те, что свои аккаунты
#      уже держат (или не берут аккаунтов вовсе — рассылка ботом, разбор).
#      Владелец выбирал 10 аккаунтов, рядом шла любая другая его операция — и
#      работали 5, а оставшиеся 5 были свободны и не нужны никому. Теперь долю
#      делят только с операциями, которые ТОЛЬКО ЧТО стартовали и своих
#      аккаунтов ещё не взяли, и делят СВОБОДНЫЙ остаток, а не весь список.
#   2. Аккаунт, который в эту секунду держал фоновый цикл (призрак, прогрев,
#      монитор — их удержание длится секунды), молча выпадал из прогона
#      насовсем: исполнитель брал то, что свободно в момент старта, и шёл
#      дальше. Теперь такие аккаунты ждём недолго (_BG_HOLD_WAIT_S) и берём.
#   3. Об отпавших не говорил никто: итог печатал «✅ 3/3», потому что знаменатель
#      — уже урезанный список. Теперь захват запоминает, кого просили и кого
#      дали (_claim_ledger), а _run_op_task дописывает в итог «не пошли в работу»
#      с причинами и не называет такую операцию выполненной целиком.

# Сколько ждать аккаунты, которые держат фоновые циклы этого процесса.
_BG_HOLD_WAIT_S = float(_int_env("OP_BG_HOLD_WAIT_SEC", 45, 0, 600))
# Опрос в памяти процесса (без БД, пока аккаунт держит фон): прогрев уступает
# за доли секунды, и операция должна забрать аккаунт так же быстро.
_BG_HOLD_POLL_S = 0.25
# Сколько секунд после старта операция без аккаунтов считается претендентом на
# долю флота. Дольше — значит, аккаунты ей не нужны (или она их уже получила
# другим путём), и резать ради неё флот соседу бессмысленно.
_FAIR_SHARE_FRESH_S = 90.0
# Когда операция этого процесса стартовала (monotonic). Пишется рядом с
# _active_op_ids.add; читается только делителем честной доли.
_op_started_mono: dict[int, float] = {}
# op_id → {"asked": {id,...}, "got": {id,...}} за весь прогон операции.
_claim_ledger: dict[int, dict[str, set[int]]] = {}


def _note_claim(op_id: int, asked_ids, got_ids) -> None:
    led = _claim_ledger.setdefault(int(op_id), {"asked": set(), "got": set()})
    led["asked"].update(int(a) for a in asked_ids)
    led["got"].update(int(a) for a in got_ids)


def _held_by_background_locked(aid: int) -> bool:
    """Держит ли аккаунт фоновый цикл этого процесса (не операция). Под _accounts_lock."""
    if aid not in _accounts_in_use or _op_shares.get(aid, 0) > 0:
        return False
    return not any(aid in held for held in _operation_account_locks.values())


async def _fair_share_rivals(op_id: int, owner_id: int | None) -> int:
    """Сколько операций владельца реально ждут свою долю флота прямо сейчас.

    Претендент — живая в ЭТОМ процессе операция, стартовавшая не дольше
    _FAIR_SHARE_FRESH_S назад и ещё не взявшая ни одного аккаунта. Операция,
    которая свои аккаунты уже держит, долю получила; делить с ней свободный
    остаток — значит оставить его без работы. Залипшие строки 'running' от
    упавших процессов в _active_op_ids не попадают вовсе.
    """
    if not owner_id or not _db_pool:
        return 0
    now = time.monotonic()
    async with _active_lock:
        live = {int(i) for i in _active_op_ids}
    for stale in [i for i in _op_started_mono if i not in live]:
        _op_started_mono.pop(stale, None)
    async with _accounts_lock:
        rivals = [
            i for i in live
            if i != int(op_id)
            and not _operation_account_locks.get(i)
            and (now - _op_started_mono.get(i, -1e9)) <= _FAIR_SHARE_FRESH_S
        ]
    if not rivals:
        return 0
    try:
        n = await _db_pool.fetchval(
            "SELECT COUNT(*) FROM operation_queue "
            "WHERE owner_id=$1 AND status='running' AND id = ANY($2::bigint[])",
            owner_id, rivals,
        )
        return max(0, min(int(n or 0), len(rivals)))
    except Exception:
        return 0


async def _wait_quick_health_release(pool, op_id, ids, *, shared, cap):
    """Wait for a witnessed local background release, never a foreign lease."""
    deadline = time.monotonic() + _BG_HOLD_WAIT_S
    if time.monotonic() >= deadline:
        return []
    watched = {}
    loop = asyncio.get_running_loop()
    async with _accounts_lock:
        if _db_pool is not pool or _shutting_down:
            return []
        generation = _db_pool_generation
        for aid in dict.fromkeys(ids):
            if aid not in _daily_provisional_leases and _held_by_background_locked(aid):
                watched[aid] = loop.create_future()
                _quick_health_release_waiters.setdefault(aid, set()).add(watched[aid])
    if not watched:
        return []
    got = []
    try:
        _note_op_demand(watched)
        while watched and (cap is None or len(got) < cap):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or _db_pool is not pool or generation is not _db_pool_generation or _shutting_down:
                break
            ready, _ = await asyncio.wait(watched.values(), timeout=remaining,
                                          return_when=asyncio.FIRST_COMPLETED)
            if not ready:
                break
            finished = [aid for aid, future in watched.items() if future in ready]
            accepted = [aid for aid in finished if watched.pop(aid).result() is True]
            if not accepted:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0 or _db_pool is not pool or generation is not _db_pool_generation or _shutting_down:
                break
            try:
                more = await asyncio.wait_for(_claim_with_provisional(
                    pool, accepted, op_id=op_id, cap=None if cap is None else cap - len(got),
                    shared=shared, after_background_wait=True, health_deadline=deadline,
                    health_generation=generation,
                ), timeout=remaining)
            except asyncio.TimeoutError:
                break
            got.extend(more)
            _drop_op_demand(more)
        return got
    finally:
        # Same event loop, no await; unregister only this caller's futures.
        for aid, future in watched.items():
            attached = _quick_health_release_waiters.get(aid)
            if attached is not None:
                attached.discard(future)
                if not attached:
                    _quick_health_release_waiters.pop(aid, None)


async def _claim_available_accounts(
    op_id: int, accounts: list, owner_id: int | None = None
) -> list:
    """Atomically claim free accounts and bind them to operation cleanup.

    Честный дележ флота (fair-share): если у владельца одновременно СТАРТУЮТ
    другие операции, которые своих аккаунтов ещё не взяли, — эта берёт
    справедливую долю свободного остатка (⌈свободные / (1 + претенденты)⌉),
    чтобы соседи реально запустились, а не падали «все аккаунты заняты».
    Иначе — весь свободный выбор: делить его не с кем (см. блок выше).

    Аккаунты, которые в момент захвата держит фоновый цикл этого процесса,
    ждём до _BG_HOLD_WAIT_S и добираем — иначе они молча выпадали бы из
    прогона. Захват дизъюнктен → одна сессия никогда не используется двумя
    операциями одновременно (защита от AUTH_KEY_DUPLICATED сохраняется).
    Кого просили и кого дали — в _claim_ledger (честный итог операции)."""
    async def _claim_pass(rows: list, cap: int | None, *, after_background_wait: bool) -> list:
        """Один проход исключающего захвата: свободные аккаунты (не больше limit)
        локально + аренда в БД. Возвращает реально выданные строки."""
        if _db_pool is not None:
            got = set(await _claim_with_provisional(
                _db_pool, [int(a["id"]) for a in rows], op_id=op_id, cap=cap,
                after_background_wait=after_background_wait,
            ))
            return [a for a in rows if int(a["id"]) in got]
        async with _accounts_lock:
            free = [a for a in rows if int(a["id"]) not in _accounts_in_use]
            if cap is not None:
                free = free[:max(0, cap)]
            claimed = free
            acc_ids = [int(a["id"]) for a in claimed]
            _accounts_in_use.update(acc_ids)
            if acc_ids:
                _operation_account_locks.setdefault(op_id, set()).update(acc_ids)
        if not acc_ids:
            return []
        # Межпроцессный арбитр: без него вторая реплика взяла бы те же сессии.
        granted = set(await _db_claim(acc_ids))
        if len(granted) != len(acc_ids):
            lost = set(acc_ids) - granted
            async with _accounts_lock:
                _accounts_in_use.difference_update(lost - _daily_provisional_leases.keys())
                held = _operation_account_locks.get(op_id)
                if held is not None:
                    held.difference_update(lost)
                    if not held:
                        _operation_account_locks.pop(op_id, None)
            claimed = [a for a in claimed if int(a["id"]) in granted]
        return claimed

    if not accounts:
        return []
    # Снятые владельцем аккаунты в проход не берём — как будто их не выбирали.
    _stopped = await _owner_stopped_accounts(op_id)
    if _stopped:
        accounts = [a for a in accounts if int(a["id"]) not in _stopped]
        if not accounts:
            return []
    shared = shared_ops_mode(owner_id)
    limit: int | None = None
    if not shared:
        rivals = await _fair_share_rivals(op_id, owner_id)
        if rivals > 0:
            async with _accounts_lock:
                n_free = sum(1 for a in accounts if int(a["id"]) not in _accounts_in_use)
            limit = max(_MIN_ACCOUNTS_PER_OP, -(-n_free // (1 + rivals)))

    async def _pass(rows, lim, *, after_background_wait: bool = False):
        if shared:
            # Совместная работа: доля флота не режется — каждая операция берёт
            # весь доступный флот, а одновременность на аккаунте ограничивает
            # OP_ACCOUNT_MAX_SHARED_OPS и общий темп подключения.
            got = set(await _claim_shared(
                op_id, [int(a["id"]) for a in rows],
                after_background_wait=after_background_wait,
            ))
            return [a for a in rows if int(a["id"]) in got]
        return await _claim_pass(rows, lim, after_background_wait=after_background_wait)

    claimed = await _pass(accounts, limit)
    got_ids = {int(a["id"]) for a in claimed}

    # A quick owner health check may wait for the exact observed local
    # background release. Other operation kinds retain the old path.
    attempt = _current_dispatch_attempt.get() if _quick_health_handoff.get() else None
    pool = _db_pool
    if pool is not None and attempt is not None and attempt[:3] == (op_id, owner_id, _WORKER_ID):
        room = None if limit is None else max(0, limit - len(got_ids))
        missing = [int(a["id"]) for a in accounts if int(a["id"]) not in got_ids]
        if missing and (room is None or room > 0):
            got_ids.update(await _wait_quick_health_release(pool, op_id, missing, shared=shared, cap=room))
        claimed = [a for a in accounts if int(a["id"]) in got_ids]
        _note_claim(op_id, [int(a["id"]) for a in accounts], got_ids)
        return claimed

    # Добор аккаунтов, занятых фоновыми циклами: их удержание короткое.
    deadline = time.monotonic() + _BG_HOLD_WAIT_S
    while len(got_ids) < len(accounts) and (limit is None or len(got_ids) < limit):
        async with _accounts_lock:
            waiting = [a for a in accounts
                       if int(a["id"]) not in got_ids
                       and _held_by_background_locked(int(a["id"]))]
        if not waiting or time.monotonic() >= deadline:
            break
        # Спрос: без него прогрев держал бы сессию весь свой дневной прогон,
        # и 45 секунд ожидания здесь почти никогда не хватало.
        _note_op_demand(int(a["id"]) for a in waiting)
        await asyncio.sleep(_BG_HOLD_POLL_S)
        more = await _pass(
            waiting, None if limit is None else limit - len(got_ids),
            after_background_wait=True,
        )
        got_ids.update(int(a["id"]) for a in more)
        _drop_op_demand(int(a["id"]) for a in more)
    if len(got_ids) > len(claimed):
        log.info("op=%d: добрал %d аккаунтов, освобождённых фоновыми циклами",
                 op_id, len(got_ids) - len(claimed))
    claimed = [a for a in accounts if int(a["id"]) in got_ids]
    _note_claim(op_id, [int(a["id"]) for a in accounts], got_ids)
    return claimed


async def _claim_shortfall_note(pool, owner_id: int, op_id: int, params: dict) -> str:
    """Строка итога о ЯВНО выбранных аккаунтах, которые операция просила, но не
    получила (или '' — если таких нет). Ледгер операции снимается."""
    led = _claim_ledger.pop(int(op_id), None)
    if not led:
        return ""
    try:
        chosen = {int(i) for i in (params.get("account_ids") or [])}
    except (TypeError, ValueError):
        return ""
    missed = (chosen & led["asked"]) - led["got"]
    if not missed:
        return ""
    try:
        frag, _ = await _diagnose_unused_accounts(
            pool, owner_id, sorted(missed), set(led["got"]))
    except Exception:
        frag = ""
    return frag or f"⚠️ Не пошли в работу {len(missed)}: заняты или недоступны"


# Как часто долгий исполнитель пересчитывает свою долю флота. Чаще не нужно:
# каждый пересчёт — это COUNT(*) по очереди владельца, а доля меняется только
# когда у него стартует или заканчивается другая операция. Число одно на всех
# исполнителей: два независимых разошлись бы молча.
_REBALANCE_EVERY_S = 20.0


async def _rebalance_claim(op_id: int, owner_id: int, held: list) -> list:
    """Честный дележ НА ЛЕТУ: отдать часть уже захваченных аккаунтов, если
    после старта операции появились другие ПАРАЛЛЕЛЬНЫЕ (running) операции
    того же владельца.

    _claim_available_accounts считает справедливую долю только в МОМЕНТ
    первого захвата. Долгая операция, стартовавшая в одиночку, забирает весь
    свободный флот и держит его до самого конца — вторая операция того же
    владельца ждёт полного завершения первой вместо совместного прогресса
    (жалоба владельца: «нужно, чтобы шли постепенно-параллельно, не падая
    из-за занятого флота»). Здесь та же формула доли, пересчитанная посреди
    прогона: если доля уменьшилась — лишнее возвращается в пул тем же путём,
    что и обычное освобождение (release_accounts), и почти сразу подхватывается
    той операцией, что ждёт (напрямую или через живую очередь _requeue_op_no_accounts).

    Не претендует на то, чтобы быть справедливым В КАЖДЫЙ момент — только
    сходится к честной доле со временем, не блокируя прогресс ни одной из
    операций и не открывая двух сессий на одном аккаунте одновременно.

    ГДЕ ЭТО УМЕСТНО — и где НЕТ. Отдать аккаунт можно там, где работа ДЕЛИТСЯ
    между аккаунтами: массовый инвайт (цели разбиты по аккаунтам) и рассылка
    ЛС (получатели разбиты так же). Там уход аккаунта означает только то, что
    операция пойдёт медленнее, а работа всё равно будет сделана.

    Нельзя там, где работа РАЗМНОЖЕНА по аккаунтам или привязана к конкретному
    аккаунту:
      * массовое вступление и выход — единица работы это пара (аккаунт,
        ссылка), каждый аккаунт вступает в ВЕСЬ список. Отданный аккаунт свои
        вступления не сделает никогда, и владелец получит меньше, чем просил,
        а не позже;
      * публикация по своим каналам (`_exec_mass_publish`,
        `_exec_bulk_post_chans`) — канал умеет публиковать только тот аккаунт,
        который им админит. Отдать его значит оставить его каналы без поста
        вообще.
    Для таких типов честный дележ — это НЕ отдавать флот посреди прогона, а
    просить меньше на входе (доля считается при захвате)."""
    if not held or not owner_id or not _db_pool:
        return held
    if shared_ops_mode(owner_id):
        # Операции делят аккаунты, а не флот: отдавать нечего.
        return held
    try:
        async with _active_lock:
            other_ids = [int(i) for i in _active_op_ids if int(i) != op_id]
        n_run = 0
        if other_ids:
            n_run = int(await _db_pool.fetchval(
                "SELECT COUNT(*) FROM operation_queue "
                "WHERE owner_id=$1 AND status='running' AND id = ANY($2::bigint[])",
                owner_id, other_ids,
            ) or 0)
        # Операции того же владельца, ПАРКОВАННЫЕ в ожидании свободного флота:
        # _requeue_op_no_accounts вернул их в status='pending' с отметкой
        # acct_wait_since, поэтому в _active_op_ids этого процесса их уже нет и
        # прежний счётчик (только 'running' среди other_ids) их НЕ видел. Из-за
        # этого операция, захватившая весь свободный флот, НИКОГДА не уступала
        # ждущему — тот крутился в «живой очереди» до предела _ACCT_WAIT_MAX_MIN
        # и падал «все аккаунты заняты» (жалоба: операция #251 «не запустилась:
        # все аккаунты 20 мин были заняты»). Теперь ждущие учитываются как
        # реальный конкурентный спрос, и держащий отдаёт им справедливую долю —
        # на следующем повторе ожидающая операция её забирает и стартует.
        n_wait = int(await _db_pool.fetchval(
            "SELECT COUNT(*) FROM operation_queue "
            "WHERE owner_id=$1 AND status='pending' AND acct_wait_since IS NOT NULL",
            owner_id,
        ) or 0)
        if not n_run and not n_wait:
            return held
        concurrency = 1 + max(0, n_run) + max(0, n_wait)
    except Exception:
        return held
    if concurrency <= 1:
        return held
    fair_share = max(_MIN_ACCOUNTS_PER_OP, -(-len(held) // concurrency))
    if len(held) <= fair_share:
        return held
    keep, give_back = held[:fair_share], held[fair_share:]
    await release_accounts([int(a["id"]) for a in give_back])
    log.info(
        "op=%d: отдал %d/%d аккаунтов в общий пул — конкурентный спрос владельца "
        "стал %d (идут %d + ждут флот %d, справедливая доля %d)",
        op_id, len(give_back), len(held), concurrency, n_run, n_wait, fair_share,
    )
    return keep


def is_account_in_use(acc_id: int) -> bool:
    """Проверить занят ли аккаунт (non-async, читает snapshot).

    ВНИМАНИЕ: это снимок памяти ТОЛЬКО своего процесса и он не резервирует
    аккаунт. Для «занять под живую сессию» — try_claim_account(s): проверка и
    захват там неразделимы и видны другим репликам.
    """
    return acc_id in _accounts_in_use


async def _claim_single_account(
    pool: asyncpg.Pool, owner_id: int, params: dict, *, op_class: str | None = None,
) -> "tuple[dict | None, dict | None]":
    """Достать аккаунт одиночной операции и АТОМАРНО захватить его под сессию.

    Возвращает (acc, None) при успехе либо (None, готовый результат-отказ) —
    вызывающий сразу возвращает второй элемент. Освобождать обязан сам:
    `await release_accounts([int(acc["id"])])` в finally.

    Один пролог на все одиночные исполнители (выход из чатов, чтение диалогов,
    удаление переписки/контактов): раньше он был скопирован в каждый, и во всех
    копиях НЕ ХВАТАЛО захвата — операция открывала живую сессию на аккаунте,
    который в этот момент мог вести массовую операцию или прогрев. Две сессии на
    одном auth-key → AUTH_KEY_DUPLICATED.
    """
    account_id = params.get("account_id")
    if not account_id:
        return None, {"status": "failed", "summary": "⚠️ account_id не указан"}
    try:
        acc = await pool.fetchrow(
            "SELECT *, (SELECT proxy_url FROM user_proxies up "
            "WHERE up.id=tg_accounts.proxy_id AND up.is_active=TRUE) AS proxy_url "
            "FROM tg_accounts WHERE id=$1 AND owner_id=$2 "
            "AND is_active=TRUE AND session_str IS NOT NULL",
            int(account_id), owner_id,
        )
    except Exception as exc:
        return None, {"status": "failed", "summary": f"⚠️ Ошибка получения аккаунта: {exc}"}
    if not acc:
        return None, {"status": "failed",
                      "summary": "⚠️ Аккаунт не найден, отключён или нет сессии"}
    # Пауза Telegram и мёртвый статус — до захвата: нет смысла занимать аккаунт,
    # которым всё равно нельзя работать. Эти операции делают десятки записывающих
    # вызовов (выход из чатов, чистка ЛС и контактов), то есть внутрь окна паузы
    # уходил бы не один запрос, а серия.
    _parked = await _single_account_parked(
        pool, int(acc["id"]), summary_key=True, op_class=op_class)
    if _parked:
        return None, _parked
    if not await try_claim_account(int(acc["id"])):
        return None, {"status": "requeue",
                      "summary": "⏳ Аккаунт занят другой операцией — попробуйте позже"}
    return dict(acc), None


# ── Глобальный губернатор темпа ─────────────────────────────────────────────
async def _governor_mult(pool, owner_id: int) -> float:
    """Живой множитель темпа от губернатора (≥1.0). Fail-open → 1.0."""
    try:
        from services import fleet_governor
        return await fleet_governor.tempo_multiplier(pool, owner_id)
    except Exception:
        return 1.0


async def _governed_delay(pool, owner_id: int, base: float) -> float:
    """Базовая пауза, растянутая по давлению флота (НЕ трогает flood-паузы)."""
    return float(base) * await _governor_mult(pool, owner_id)


async def _governed_sleep(pool, owner_id: int, base: float) -> None:
    await asyncio.sleep(await _governed_delay(pool, owner_id, base))


async def _on_account_banned(pool, owner_id: int, acc_id: int, where: str,
                             *, bot=None, event_type: str = "ban_detected",
                             severity: str = "critical") -> None:
    """Реакция на бан: мгновенно сбросить кэш губернатора (чтобы темп упал СЕЙЧАС,
    а не через 45с), записать риск-сигнал и событие в память организма и
    проверить, не идёт ли ВОЛНА банов (Anti-Storm). Fail-open.

    `event_type`/`severity` — чем именно кончился аккаунт. По умолчанию бан
    Telegram: критический сигнал, который считает Anti-Storm и видит гейт
    операций. Мёртвая сессия приходит сюда же (губернатор и память организма
    нужны и ей), но критическим сигналом НЕ становится: волна отозванных
    сессий — не чистка Telegram, и усыплять из-за неё флот нечего.
    """
    try:
        from services import fleet_governor
        fleet_governor.invalidate(owner_id)
    except Exception:
        pass
    # Риск-сигнал в restriction_events. ДО Anti-Storm: он считает окно по этой
    # же таблице, и бан, из-за которого его позвали, обязан попасть в счёт.
    # Без этой записи предохранитель против волны банов видел ноль всегда —
    # писали в таблицу только shadowban_monitor и drift_detector, а находки
    # бана самим продуктом не попадали в неё вообще.
    try:
        from services import infra_memory as _im_rec
        await _im_rec.record_account_restriction(
            pool, owner_id, acc_id, event_type,
            severity=severity, details={"where": where})
    except Exception:
        pass
    try:
        from services.organism import spine
        await spine.emit(pool, owner_id, "ban", {"account_id": acc_id, "where": where})
    except Exception:
        pass
    # Anti-Storm: событийный предохранитель. Считает РАЗНЫЕ пострадавшие аккаунты
    # за окно и при всплеске переводит флот в глубокий сон, переждать чистку.
    try:
        from services import anti_storm
        await anti_storm.check_and_arm(pool, owner_id, bot=bot)
    except Exception:
        pass


# Решение владельца: приглашённым НЕ слать приветствие в личку. Свежеприглашённый
# незнакомец, которому в ЛС падает автосообщение, — это и триггер антиспама
# Telegram, и повод уйти из чата (людей и так заваливает уведомлениями при
# инвайте). Выключатель хранит машинерию (A/B, дедуп, retention-маркер) на случай
# осознанного включения в будущем, но по умолчанию ЛС-приветствие не уходит.
_INVITE_WELCOME_DM_ENABLED = False


async def _chain_welcome(pool, owner_id: int, op_id: int, params: dict) -> None:
    """Шов «Инвайт → Welcome»: после успешного инвайта разослать приветствие тем,
    кто РЕАЛЬНО добавлен (operation_log.status='ok'). Только методы, где ok = член
    группы (direct/admin) — при 'link' само приглашение и есть DM. Fail-open.

    По решению владельца ЛС-приветствие приглашённым отключено (см.
    _INVITE_WELCOME_DM_ENABLED): даже с заполненным полем welcome ничего не
    уходит, чтобы не спамить и не выгонять только что вступивших."""
    if not _INVITE_WELCOME_DM_ENABLED:
        return
    w = params.get("welcome")
    if not isinstance(w, dict):
        return
    method = str(params.get("invite_method") or "direct").lower()
    if method not in ("direct", "admin"):
        return
    from services import ab_engine
    # A/B welcome: несколько вариантов приветствия → делим вступивших поровну и
    # меряем доставку так же, как рассылку (ab_batch/ab_variant, экран A/B).
    variants = ab_engine.clean_variants(w.get("variants"))
    text = (w.get("text") or "").strip()
    if not variants and not text:
        return
    try:
        # Отбираем по МАРКЕРУ ИСХОДА, а не по голому 'ok'. Раньше фильтр
        # исключал мета-цель 'promote', но НЕ 'promote_trick' — и приветствие
        # уходило в личку несуществующему пользователю с таким именем: пустая
        # трата отправки, мусор в журнале и лишний повод для флуда.
        rows = await _safe_fetch(
            pool,
            "SELECT DISTINCT target FROM operation_log WHERE op_id=$1 AND status='ok' "
            "AND message='joined' AND target IS NOT NULL", op_id)
        # Служебные строки журнала — общий список в operation_bus (здесь он
        # когда-то и появился, но без 'link_fallback').
        _meta = set(_obus_reg.SERVICE_TARGETS)
        targets = [r["target"] for r in (rows or []) if r["target"] and r["target"] not in _meta]
        if not targets:
            return
        acc_ids = [int(x) for x in (params.get("account_ids") or []) if str(x).isdigit()]
        if not acc_ids:
            arows = await _safe_fetch(
                pool,
                "SELECT id FROM tg_accounts WHERE owner_id=$1 AND is_active "
                "AND session_str IS NOT NULL", owner_id)
            acc_ids = [int(r["id"]) for r in (arows or [])]
        if not acc_ids:
            return
        delay = int(w.get("delay") or 45)
        from services import operation_bus
        import time as _t
        _CH = 1000
        # мс-гранулярность: два welcome-A/B в одну секунду не сольются в один батч
        ab_batch = int(_t.time() * 1000) if variants else None
        if variants:
            groups = ab_engine.split_audience(targets, len(variants))
            plan = [(variants[i], f"A/B#{i + 1}", groups[i]) for i in range(len(variants))]
        else:
            plan = [(text, "", targets)]
        for vtext, vlabel, vtargets in plan:
            for i in range(0, len(vtargets), _CH):
                chunk = vtargets[i:i + _CH]
                if not chunk:
                    continue
                tag = (vlabel + " ") if vlabel else ""
                await operation_bus.submit(
                    pool, owner_id, "bulk_dm_adhoc",
                    {"account_ids": acc_ids, "usernames": chunk, "text": vtext,
                     "delay": delay, "ab_variant": vlabel or None, "ab_batch": ab_batch},
                    total_items=len(chunk),
                    label=f"{tag}Welcome вступившим ч.{i // _CH + 1}: {len(chunk)}")
        log.info("chain_welcome op=%d owner=%s → %d получателей (A/B=%s)",
                 op_id, owner_id, len(targets), len(variants) or 0)
    except Exception:
        log_exc_swallow(log, f"_chain_welcome op={op_id}")


# ── Retry Intelligence ─────────────────────────────────────────────────────────
# Классификация ошибок операций и нормализация результата вынесены в
# services/op_errors.py (распил монолита). Импортируем обратно, чтобы
# op_worker._classify_op_error / _FATAL_ERRORS / _normalize_result и т.п.
# остались доступны как раньше (публичный/приватный контракт не изменился).
from services import op_status

_REVIVE_AFTER_RESTART = op_status.REVIVE_AFTER_RESTART
from services.op_errors import (  # noqa: E402,F401
    _RETRYABLE_ERRORS,
    _FATAL_ERRORS,
    _FATAL_MSG_PATTERNS,
    _FLOOD_PATTERNS,
    _PEER_FLOOD_PATTERNS,
    _NETWORK_PATTERNS,
    _SESSION_CONFLICT_PATTERNS,
    _DEAD_SESSION_PATTERNS,
    _is_session_conflict_error,
    _normalize_result,
    _classify_op_error,
    _is_network_or_proxy_error,
    _is_dead_session_error,
)


async def _record_network_isolation(
    pool: asyncpg.Pool,
    account_id: int,
    action_type: str,
    operation_id: int,
    error_text: str,
    cooldown_s: int = 15 * 60,
) -> None:
    await _safe_execute(
        pool,
        """UPDATE tg_accounts
           SET cooldown_until = GREATEST(
                   COALESCE(cooldown_until, NOW()),
                   NOW() + ($2 * INTERVAL '1 second')
               ),
               acc_status = 'cooldown',
               status_reason = $3
           WHERE id = $1""",
        account_id,
        cooldown_s,
        f"network/proxy failure ({action_type}): {error_text[:180]}",
        log_ctx=f"[network_isolation acc={account_id}]",
    )
    try:
        from services import account_health

        account_health.update_after_failure(account_id, action_type, is_flood=False)
    except Exception:
        log_exc_swallow(
            log,
            f"op_worker: account_health network isolation failed for account_id={account_id}",
        )
    await _journal_write(
        pool,
        "INSERT INTO operation_log(op_id, step_num, target, status, message) VALUES($1,0,$2,'error',$3)",
        operation_id,
        str(account_id),
        f"Аккаунт изолирован на {cooldown_s}s из-за сетевого/прокси сбоя: {error_text[:160]}",
        log_ctx=f"[network_isolation_log op={operation_id}]",
    )


async def _failed_after_the_op_was_closed(
    pool: "asyncpg.Pool", op_id: int, op_type: str, exc: Exception, *,
    acknowledged_status: str | None = None,
) -> bool:
    """Исключение пришло ПОСЛЕ записи терминального статуса? Тогда это не провал.

    Обработчик ошибок в `_run_op_task` накрывает весь успешный путь, включая
    всё, что идёт после закрытия операции: отчёт владельцу, графики,
    подписанный аудит, память организма. Одна ошибка там превращала
    ВЫПОЛНЕННУЮ операцию в провал: владелец получал «❌» вслед за «✅»,
    аккаунтам писался неуспех — то есть падал trust и губернатор тормозил весь
    флот, — а на графике одна операция давала два исхода.

    Откуда там исключение (проверено по коду, а не предположено): графики,
    аудит и само уведомление бросить не могут — у `_announce_op_outcome`
    каждый канал в своём try, `_audit` обещает «никогда не бросает», а
    `db.notify_if_enabled` повторяет отправку при временном отказе Bot API;
    клавиатура отчёта может быть пропущена, если callback не собрался.
    Здесь остаётся защита на случай неожиданного сбоя после закрытия —
    например, при продлении расписания `_reschedule_recurring`.

    Сам статус в БД при этом не менялся: и запись провала, и `_maybe_requeue`
    стоят под `status NOT IN terminal`. То есть от «провала» здесь оставались
    ровно последствия и ни одного полезного решения.

    Если эта попытка уже получила подтверждение терминальной записи, новый
    запрос не нужен. Иначе читаем сохранённый статус; без терминального
    подтверждения оставляем обычный разбор исключения.
    """
    status = acknowledged_status
    if not op_status.is_terminal(status):
        row = await _retrying_fetchrow(
            pool, "SELECT status FROM operation_queue WHERE id=$1", op_id,
            log_ctx=f"[run_op_report_failure op={op_id}]")
        if row is None or not op_status.is_terminal(row["status"]):
            return False
        status = row["status"]
    log.error(
        "op_worker: op=%d уже закрыта со статусом %s, а отчёт о ней упал (%s) — "
        "исход не переписываем и провал не докладываем",
        op_id, status, type(exc).__name__,
    )
    _reliability_metric("infragram_op_report_after_close_total", op_type=op_type)
    return True


async def _maybe_requeue(
    pool: asyncpg.Pool, op_id: int, exc: Exception, params: dict, op_type: str,
    bot=None, owner_id: int | None = None, *, dispatch_claimed_at=None,
) -> bool:
    """
    Если ошибка ретраевая и retry_count < max_retries — сбросить операцию в pending.
    Возвращает True если операция поставлена на повторную попытку.
    
    Smart Retry features:
    - FloodWait: wait exactly as Telegram requests + jitter
    - PeerFlood: rotate to different account, 48h cooldown
    - AUTH_KEY dead: immediate deactivation, no retry
    - CHANNEL_PRIVATE: skip channel permanently
    """
    kind = _classify_op_error(exc)
    if kind in ("fatal", "skip"):
        return False

    claim = (owner_id, _WORKER_ID, dispatch_claimed_at) if dispatch_claimed_at is not None else ()
    claim_read = (" AND status='running' AND owner_id=$2 AND claimed_by=$3 AND started_at=$4"
                  if claim else "")
    # A delayed worker must not even use the budget belonging to its successor.
    row = await _retrying_fetchrow(
        pool,
        "SELECT retry_count, max_retries FROM operation_queue WHERE id=$1" + claim_read,
        op_id, *claim,
        log_ctx=f"[maybe_requeue op={op_id}]",
    )
    if not row:
        # Не прочитали бюджет и со второго раза — повтор не ставим: ставить его
        # вслепую значит крутить операцию без предела. Отказ честен (владелец
        # увидит провал и сможет запустить сам), но он же и дорог, поэтому
        # чтение идёт через дверь с повтором, а не через `_safe_fetchrow`.
        return False
    retry_count = (row["retry_count"] or 0) + 1
    # `or 3` здесь был дырой: ноль — это «НЕ повторять», и `or` превращал его в
    # три автоматических повтора. Тип, у которого ретраи выключены осознанно
    # (`create_chatlist_folder`: «Экспорт не идемпотентен — каждый прогон плодит
    # ссылку»), получал ровно то, от чего его автор защищался. Тройка остаётся
    # фолбэком только для NULL, то есть для строк без заданного предела.
    _mr = row["max_retries"]
    max_retries = 3 if _mr is None else int(_mr)

    if retry_count > max_retries:
        return False

    flood_wait = extract_flood_wait(exc, str(exc))
    
    # Smart backoff calculation
    if kind == "peer_flood":
        # PeerFlood: 48h cooldown + rotate account
        backoff = 48 * 3600
        log.info("op_worker: PeerFlood for op=%d — 48h cooldown, rotate account", op_id)
    elif kind == "flood" and flood_wait > 0:
        # FloodWait: wait exactly as Telegram requests + 60s jitter
        backoff = min(flood_wait + 60, 24 * 3600)
        log.info("op_worker: FloodWait %ds for op=%d — waiting %ds", flood_wait, op_id, backoff)
    else:
        # Exponential backoff with jitter for other errors
        backoff = min(30 * (2 ** (retry_count - 1)), 600)
        backoff = int(backoff * (0.8 + 0.4 * random.random()))  # ±20% jitter

    account_ids = [int(acc_id) for acc_id in (params.get("account_ids") or [])]
    try:
        from services import flood_engine

        for account_id in account_ids:
            if kind == "peer_flood":
                await flood_engine.record_peer_flood(
                    pool,
                    account_id,
                    action_type=op_type,
                    operation_id=op_id,
                )
            elif kind == "flood":
                await flood_engine.record_flood(
                    pool,
                    account_id,
                    flood_wait or 60,
                    action_type=op_type,
                    operation_id=op_id,
                )
    except Exception as penalty_exc:
        log.warning(
            "op_worker: failed to persist %s penalty for op %d: %s",
            kind,
            op_id,
            penalty_exc,
        )

    claim_write = (
        " AND status='running' AND owner_id=$5 AND claimed_by=$6 AND started_at=$7"
        " AND COALESCE(retry_count,0)=$8 AND (max_retries IS NULL OR max_retries >= $1)"
        " AND pause_requested IS NOT TRUE AND requires_approval IS NOT TRUE"
        " AND (scheduled_for IS NULL OR scheduled_for<=now())"
        if claim else ""
    )
    res = await _retrying_execute(
        pool,
        """UPDATE operation_queue
            SET status='pending',
                retry_count=$1,
                last_error=$2,
                -- Повтор по ошибке исполнителя — это НОВАЯ попытка сделать
                -- работу, а не продолжение ожидания флота. Старая отметка иначе
                -- провалила бы её на первом же занятом флоте.
                acct_wait_since=NULL,
                scheduled_for=now() + make_interval(secs => $4::numeric),
                started_at=NULL,
                done_items=0
            WHERE id=$3
              AND status NOT IN """ + op_status.sql_terminal_list() + claim_write,
        retry_count,
        str(exc)[:300],
        op_id,
        float(backoff),
        *(claim + (retry_count - 1,) if claim else ()),
        log_ctx=f"[maybe_requeue_update op={op_id}]",
        where="maybe_requeue",
    )
    if str(res or "").strip() == "ERROR":
        # Запись не прошла даже с повтором — в очередь операция НЕ вернулась.
        # Ответить «поставлена» значило бы худшее из двух: повтора нет, и
        # вызывающий, поверив, не доложит владельцу о провале — операция
        # исчезает молча. Честно говорим «не поставлена».
        return False
    if str(res or "").strip().endswith(" 0"):
        log.info("op_worker: op %d retry not recorded (state, attempt or owner control changed)", op_id)
        return False
    log.info(
        "op_worker: op %d queued for retry %d/%d in %ds",
        op_id,
        retry_count,
        max_retries,
        backoff,
    )
    # Долгая пауза без объяснения выглядит как зависшая операция: в очереди
    # «ожидает» и ни слова о причине. А паузы здесь бывают в СУТКИ — FloodWait
    # ждётся ровно столько, сколько попросил Telegram (до 24 часов), PeerFlood
    # откладывает на 48. Тот же класс молчания, что уже закрыт у отложенного
    # возврата в очередь (_defer_op_for_flood): и тот, и этот путь делают
    # `return` до общего блока финальных уведомлений, поэтому владелец не
    # получал ничего. Молчание обходится дороже сообщения — владелец начинает
    # отменять и запускать заново, добирая новых ограничений.
    if backoff >= _DEFER_NOTIFY_MIN_S:
        _hours, _mins = divmod(int(backoff) // 60, 60)
        _when = f"{_hours} ч {_mins} мин" if _hours else f"{_mins} мин"
        _why = {
            "peer_flood": "Telegram пометил аккаунт за рассылку",
            "flood": "Telegram попросил паузу",
        }.get(kind, "временная ошибка")
        await _notify_owner_about_op(
            pool, bot, owner_id,
            f"⏸ <b>Операция #{op_id}</b> продолжится через {_when} "
            f"(попытка {retry_count} из {max_retries}): {_why}.\n\n"
            f"Она возобновится сама, отменять и запускать заново не нужно — "
            f"повторный запуск только добавит ограничений."
            + (f"\n\n<i>{str(exc)[:200]}</i>" if str(exc) else ""),
            dedup_key=f"retry:{op_id}:{retry_count}", op_id=op_id,
        )
    return True


# ── Аккаунты для массовых операций: ОДИН источник правды ─────────────────────
# Этот SELECT был скопирован по файлу девять раз, и во всех копиях не хватало трёх
# полей, которые читает `account_manager._make_client` при выборе транспорта:
#
#   • `proxy_id` — «привязан ли аккаунт к прокси». Ключевой момент: если прокси
#     назначен, но сейчас НЕАКТИВЕН,JOIN отдаёт proxy_url=NULL. Без proxy_id
#     аккаунт выглядит «свободным», и политика разрешает подключить его НАПРЯМУЮ
#     — а он привязан к IP того прокси. Telegram отвечает AUTH_KEY_DUPLICATED и
#     УБИВАЕТ сессию. Аккаунт после этого не работает вообще; снаружи это ровно
#     «операция ничего не делает». Об этой ловушке прямо предупреждает комментарий
#     в `account_manager._pick_proxy`, но массовые исполнители поле не выбирали.
#   • `cf_relay_url` — транспорт через Cloudflare-релей. Без него аккаунт на релее
#     терял свой транспорт и уходил напрямую с адреса сервера.
#   • `owner_id` — по нему `_make_client` находит ПОЛИТИКУ прокси владельца
#     (`_OWNER_PROXY_POLICY`). Без него строгая политика, включённая пользователем,
#     в массовых операциях молча не применялась.
#
# Дальше — один текст на всех: разойтись копиям больше негде.
# _ACC_COLS удалён: все использования переведены на resource_selector.select_all_active


def _acc_has_bound_proxy(acc) -> bool:
    """Привязан ли аккаунт к КОНКРЕТНОМУ прокси: назначен proxy_id ЛИБО есть активный
    proxy_url. Зеркалит `has_assigned_proxy` в account_manager._resolve_client_proxy.

    Аккаунт БЕЗ такой привязки ходит напрямую/через пул — его сбой подключения это НЕ
    «прокси недоступен», и смена IP ему auth key не ломает (нет IP, к которому сессия
    привязана). Поэтому советовать такому аккаунту «исправьте прокси» — ложь, которая
    уводит пользователя чинить несуществующую проблему."""
    try:
        return bool(acc.get("proxy_id")) or bool(str(acc.get("proxy_url") or "").strip())
    except AttributeError:
        return False


def _proxy_skip_reason(acc) -> tuple[str, str]:
    """(текст в лог, текст пользователю) при изоляции аккаунта после proxy_error в
    bound-режиме. Для привязанного к прокси — «исправьте прокси»; для аккаунта, которому
    прокси НЕ назначали, — честно про сессию/сеть (см. `_acc_has_bound_proxy`)."""
    if _acc_has_bound_proxy(acc):
        return (
            "прокси недоступен — пропуск оставшихся (смена IP ломает auth key)",
            "❌ Прокси недоступен — смена IP ломает auth key. Исправьте прокси.",
        )
    return (
        "без назначенного прокси не подключился (сессия/сеть) — пропуск оставшихся",
        "❌ Не удалось подключиться (сессия/сеть). Аккаунту прокси не назначен — "
        "проверьте сеть/сессию или назначьте прокси (это не проблема прокси).",
    )


def interleave_by_source(pairs: list) -> list:
    """Разложить цели так, чтобы соседние шли из РАЗНЫХ источников.

    Аудитория приходит из БД сгруппированной: сначала все, кого спарсили из
    одного канала, потом все из следующего. При инвайте это заметная подпись:
    аккаунт подряд приглашает сорок человек из @channelX, потом другой аккаунт —
    сорок из @channelY. Люди из одного источника похожи между собой (близкие
    id, общая подписка, часто общий интерес), и такой залп читается ровно как
    то, чем является: выгрузили список и залили пачкой.

    Перемешиваем не случайно, а РАВНОМЕРНО: каждому элементу даётся дробная
    позиция внутри своего источника, и всё сортируется по ней. Так источник из
    двух человек не слипнется в начале, а источник из двухсот не осядет
    сплошным хвостом — что случилось бы при простом круговом обходе, когда
    маленькие вёдра кончаются раньше.

    Один источник (или ни одного) — возвращаем как есть: перетасовывать нечего,
    а лишняя перестановка только сломала бы понятный пользователю порядок.
    """
    buckets: dict[str, list] = {}
    for ref, src in pairs:
        buckets.setdefault(str(src or ""), []).append(ref)
    if len(buckets) <= 1:
        return [ref for ref, _ in pairs]

    ranked: list[tuple[float, str, object]] = []
    for key, items in buckets.items():
        n = len(items)
        for i, ref in enumerate(items):
            ranked.append(((i + 0.5) / n, key, ref))
    ranked.sort(key=lambda t: (t[0], t[1]))
    return [ref for _, _, ref in ranked]


async def bump_daily_stats(
    pool: asyncpg.Pool,
    account_id: int,
    *,
    ok: int = 0,
    fail: int = 0,
    floods: int = 0,
    invites: int = 0,
) -> None:
    """Накопить суточные счётчики аккаунта в `account_daily_stats`.

    Таблица существовала с schema_v41, но НИКОГДА не заполнялась — это прямо
    признано в комментарии `infra_analytics.cb_infra_daily_stats`, где запрос
    пришлось переписать на operation_audit в обход неё. Из-за этого у системы не
    было суточной истории «сколько приглашено / сколько успешно / сколько флудов»
    на аккаунт, а без неё невозможны ни самообучающийся лимитер, ни карточка
    аккаунта, ни аналитика по флоту.

    UPSERT по (account_id, stat_date): счётчики накапливаются за сутки.
    Никогда не бросает — статистика не должна ронять массовую операцию.
    """
    if not account_id or not (ok or fail or floods or invites):
        return
    try:
        await pool.execute(
            """INSERT INTO account_daily_stats(
                   account_id, stat_date, actions_ok, actions_fail,
                   flood_events, invites_ok)
               VALUES($1, CURRENT_DATE, $2, $3, $4, $5)
               ON CONFLICT (account_id, stat_date) DO UPDATE SET
                   actions_ok   = account_daily_stats.actions_ok   + EXCLUDED.actions_ok,
                   actions_fail = account_daily_stats.actions_fail + EXCLUDED.actions_fail,
                   flood_events = account_daily_stats.flood_events + EXCLUDED.flood_events,
                   invites_ok   = account_daily_stats.invites_ok   + EXCLUDED.invites_ok""",
            int(account_id), int(ok), int(fail), int(floods), int(invites),
        )
    except Exception:
        log.debug("bump_daily_stats failed acc=%s", account_id, exc_info=True)


async def _audit(
    pool: asyncpg.Pool,
    owner_id: int,
    action: str,
    result: str,
    operation_id: int | None = None,
    account_id: int | None = None,
    target: str | None = None,
    error_msg: str | None = None,
    flood_wait_s: int | None = None,
    duration_ms: int | None = None,
) -> None:
    """Записать событие в operation_audit. Никогда не бросает исключений."""
    try:
        await pool.execute(
            """INSERT INTO operation_audit(
                   owner_id, operation_id, account_id, action, target,
                   result, error_msg, flood_wait_s, duration_ms
               ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)""",
            owner_id,
            operation_id,
            account_id,
            action,
            target,
            result,
            error_msg,
            flood_wait_s,
            duration_ms,
        )
    except Exception as e:
        log.warning(
            "audit write failed for op=%s action=%s: %s", operation_id, action, e
        )


async def write_op_audit(
    pool: asyncpg.Pool,
    owner_id: int,
    action: str,
    result: str,
    target: str | None = None,
    account_id: int | None = None,
    error_msg: str | None = None,
    flood_wait_s: int | None = None,
    duration_ms: int | None = None,
) -> None:
    """Public wrapper for _audit — use from handlers that bypass op_worker queue."""
    await _audit(
        pool,
        owner_id=owner_id,
        action=action,
        result=result,
        operation_id=None,
        account_id=account_id,
        target=target,
        error_msg=error_msg,
        flood_wait_s=flood_wait_s,
        duration_ms=duration_ms,
    )


_active_op_ids: set[int] = set()
# Strong-ссылки на запущенные задачи операций. _active_op_ids хранит лишь int-id;
# сам объект задачи, созданный create_task, event loop держит только СЛАБОЙ ссылкой
# → без этого набора GC мог бы собрать выполняющуюся операцию до завершения (тихая
# смерть на самом критичном пути). done-callback снимает ссылку по завершении.
_active_op_tasks: set[asyncio.Task] = set()
# Exact positive pre-handler proof for planned handoff, tied to the Task object.
_active_health_shutdown_claims: dict[asyncio.Task, tuple[tuple, asyncio.Event]] = {}
_active_lock = asyncio.Lock()

# Процесс получил SIGTERM и сворачивается (см. shutdown()). Поллер очереди
# перестаёт забирать новые операции: взять операцию в 'running' за секунду до
# закрытия пула — значит оставить её сиротой в очереди и потратить единицу
# бюджета живучести ни за что.
_shutting_down = False

# Per-owner semaphores: не более _MAX_PARALLEL_PER_OWNER параллельных операций на владельца
_owner_semaphores: dict[int, asyncio.Semaphore] = {}

# Сколько ждать место в семафоре владельца, прежде чем вернуть операцию в очередь.
#
# Почему ждать нельзя бесконечно. Авторитетный гейт параллельности на владельца
# стоит в SQL поллера (`owner_running` + `running_count + owner_pending_rank <=
# лимит`) и считает ВСЕ процессы, а не свой. Семафор остался как местная
# подстраховка, и он только блокирует — пропустить лишнее он не может. Но
# блокирует он ПОСЛЕ того, как поллер уже поставил операции status='running' и
# записал её в _active_op_ids. Пока она стоит в семафоре, владелец видит
# «выполняется» с нулевым прогрессом, операция держит слот из восьми общих, а
# сторож зависших её НЕ трогает — именно потому, что она в _active_op_ids. То
# есть ждать здесь значит повторить ровно тот симптом, ради которого гейт и
# переносили в SQL (см. комментарий в _process_pending).
#
# 30 секунд — с запасом на штатную причину занятости: соседняя задача того же
# владельца вернула операцию в очередь изнутри себя и доигрывает finally
# (освобождение аккаунтов, уведомление владельцу). Не дождались — не висим в
# 'running', а честно уходим в очередь с короткой отсрочкой.
_OWNER_SEM_WAIT_S = _int_env("OP_OWNER_SEM_WAIT_SEC", 30, 1, 600)

# Отсрочка повтора, когда место в семафоре не освободилось.
_OWNER_SEM_DEFER_S = 20


@contextlib.asynccontextmanager
async def _releasing(sem: asyncio.Semaphore):
    """Отпустить УЖЕ захваченный семафор на выходе из блока.

    Нужен, чтобы захват шёл с потолком по времени (`wait_for(acquire())`), а
    освобождение осталось таким же надёжным, как у `async with sem`.
    """
    try:
        yield
    finally:
        sem.release()


async def _release_op_for_owner_limit(pool: "asyncpg.Pool", op_id: int) -> None:
    """Вернуть операцию в очередь, если место в семафоре владельца не дождались.

    Тот же приём, что у открытой цепи предохранителя
    (`_release_op_for_circuit`): операция уже помечена 'running' поллером, и
    выйти из задачи, не вернув её в очередь, значило бы оставить фантомный слот
    до сторожа зависших, то есть на час. done_items=0 — как у всех возвратов в
    очередь: при следующем прогоне прогресс считается заново, иначе счётчик
    копится поверх прошлого (класс «done > total»).

    acct_wait_since=NULL — тоже как у всех остальных возвратов, и единственный
    возврат, где этого НЕ было. Отметка копится в ожидании свободного флота, и
    по ней `_requeue_op_no_accounts` проваливает операцию, прождавшую
    _ACCT_WAIT_MAX_MIN. Операция, однажды ждавшая флот 19 минут и вернувшаяся
    сюда по ВНУТРЕННЕЙ причине (занят семафор владельца), наследовала чужой
    отсчёт: на следующем прогоне первая же секунда занятого флота закрывала её
    текстом «все аккаунты 20 мин были заняты». Возврат по месту в семафоре —
    новая попытка, а не продолжение ожидания.
    """
    await _retrying_execute(
        pool,
        "UPDATE operation_queue SET status='pending', started_at=NULL, done_items=0, "
        "acct_wait_since=NULL, "
        "scheduled_for = now() + make_interval(secs => $2) WHERE id=$1"
        f" AND status NOT IN {op_status.sql_terminal_list()}",
        op_id,
        float(_OWNER_SEM_DEFER_S),
        log_ctx=f"[owner_sem_release op={op_id}]",
        where="owner_sem_release",
        lost="возврат по занятому семафору владельца потерян — фантомный слот на час",
    )
_owner_sem_lock = asyncio.Lock()


async def _get_owner_semaphore(owner_id: int) -> asyncio.Semaphore:
    """Вернуть (или создать) семафор для конкретного owner_id."""
    async with _owner_sem_lock:
        if owner_id not in _owner_semaphores:
            _owner_semaphores[owner_id] = asyncio.Semaphore(_MAX_PARALLEL_PER_OWNER)
        return _owner_semaphores[owner_id]


# Обслуживающие операции: пользователю НЕ нужен поминутный прогресс, только итог.
# Иначе длинная синхронизация контактов флота (28 акк.) спамила «0%» каждую минуту
# (жалоба: «уведомления об одной и той же операции каждую минуту»). Для них монитор
# прогресса не запускаем — придёт одно финальное уведомление.
_QUIET_PROGRESS_OPS = {"contacts_sync"}

# Cache for _is_cancelled: op_id -> (result: bool, checked_at: float)
_cancel_cache: dict[int, tuple[bool, float]] = {}

# Прогоны, которые стоят на месте ОСОЗНАННО: op_id → monotonic-дедлайн паузы.
# Заполняет `_pause_watching_for_cancel`, читает сторож застоя: оба живут в
# одном процессе с самой задачей операции, поэтому делить это состояние не с
# кем (и нечего — после рестарта ни задачи, ни её паузы уже нет).
_declared_pause_until: dict[int, float] = {}
_CANCEL_CACHE_TTL = 5.0  # seconds between DB checks in tight loops


def declare_op_pause(op_id, seconds: float) -> None:
    """Объявить сторожу застоя ОСОЗНАННУЮ паузу прогона (пейсинг/ночь/флуд).

    Пока пауза активна, сторож (`_run_with_stall_guard`) не считает замерший
    `done_items` застоем, а потолок прогона разрешается штатным продолжением,
    а не ошибкой. Нужна исполнителям, которые спят в СВОЁМ цикле (напр.
    `dm_engine.run_campaign`: тихие часы до 10ч, флуд-паузы) и потому не ходят
    через `bounded_flood_sleep`, который объявляет паузу сам. Fail-open:
    невалидный op_id просто игнорируется.
    """
    if op_id is None:
        return
    try:
        _declared_pause_until[int(op_id)] = time.monotonic() + float(seconds)
    except (TypeError, ValueError):
        pass


def clear_op_pause(op_id) -> None:
    """Снять объявленную паузу (прогон снова под обычным сторожем застоя)."""
    if op_id is None:
        return
    try:
        _declared_pause_until.pop(int(op_id), None)
    except (TypeError, ValueError):
        pass

async def _progress_monitor(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, op_type: str
) -> None:
    """Прогресс операции — ОДНО живое уведомление, обновляемое на месте.

    РАЗРЫВ (жалоба владельца). Монитор слал обычное уведомление на каждый
    сдвиг процента и ещё по одному на вехах 25/50/75%. В ленте это выглядело
    как «Операция #929 — 75%», «70%», «50%», «25%», «20%», «0%» — шесть
    строк об одном деле подряд, за которыми терялось всё остальное; в личке
    бота — шесть сообщений.

    Теперь у прогона один `live_key` (schema_v388): строка ленты обновляется
    на месте, сообщение в личке правится. Отдельных вех больше нет — веха
    была способом сказать «дело движется», а живое сообщение говорит это
    самим процентом. Значимые события (старт, итог, ошибка) остаются
    обычными уведомлениями: это события, а не состояние.
    """
    live_key = f"op-progress:{op_id}"
    _heartbeat_sent = False
    _ticks_without_total = 0
    _last_update_sent = 0.0
    _last_sent_pct = None  # только ограничитель обновлений, не оценка готовности

    try:
        while True:
            await asyncio.sleep(15)
            try:
                row = await _safe_fetchrow(
                    pool,
                    "SELECT total_items, done_items, status FROM operation_queue WHERE id=$1",
                    op_id,
                    log_ctx=f"[progress_monitor op={op_id}]",
                )
                if not row or row["status"] != "running":
                    break
                total = row["total_items"] or 0
                done = row["done_items"] or 0
                
                if total <= 0:
                    # total_items not set yet — send a "still running" heartbeat
                    _ticks_without_total += 1
                    if _ticks_without_total >= 8 and not _heartbeat_sent:
                        _heartbeat_sent = True
                        await db.notify_if_enabled(
                            pool, bot, owner_id, "op_complete",
                            _operation_notice_title(op_id, op_type, "в процессе…", "⏳"),
                            dedup_key=f"progress:{op_id}",
                            link=_operation_notice_link(op_id),
                            reply_markup=_operation_notice_markup(op_id),
                            live_key=live_key,
                        )
                    continue
                _ticks_without_total = 0
                # Цифры очереди могут включать предыдущую попытку, поэтому
                # скорость от старта этой попытки и ETA не вычисляются.
                measured = 0 <= done <= total
                pct = int(done * 100 / total) if measured else "inconsistent"

                # Период и ключ обновления сохраняем; pct используется только
                # для отсечения повторных правок сообщения, не в тексте.
                now = time.time()
                if now - _last_update_sent >= 30 and pct != _last_sent_pct:
                    _last_update_sent = now
                    _last_sent_pct = pct
                    if not measured:
                        detail = "Счётчики расходятся. Текущий прогресс не подтверждён."
                    else:
                        state = ("Итог ещё не подтверждён" if done == total
                                 else "Время завершения неизвестно")
                        detail = f"По счётчику: {done} из {total}\n{state}"
                    await db.notify_if_enabled(
                        pool, bot, owner_id, "op_complete",
                        _operation_notice_title(op_id, op_type, "в процессе…", "⏳") + "\n" + detail,
                        dedup_key=f"progress:{op_id}",
                        link=_operation_notice_link(op_id),
                        reply_markup=_operation_notice_markup(op_id),
                        live_key=live_key,
                    )
                
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("_progress_monitor: error for op %d: %s", op_id, e)
    except asyncio.CancelledError:
        pass
    finally:
        _cancel_cache.pop(op_id, None)
        # Дело кончилось — живой строки в ленте больше нет: иначе рядом с
        # «Операция #929 завершена» остался бы висеть её же «75%» и врал бы,
        # что что-то идёт прямо сейчас.
        try:
            await db.notify_live_done(pool, owner_id, live_key)
        except Exception:
            log.debug("progress_monitor: живая строка не убрана op=%s", op_id)


async def _finish_poisoned_op(pool: "asyncpg.Pool", row, *, source: str,
                             bot=None) -> None:
    """Дозакрыть операцию, остановленную по исчерпании бюджета живучести.

    Оба сторожа гасят такие операции одним общим UPDATE — он атомарен и это
    правильно, но дальше операция оставалась недозакрытой:

      * статус. Ровный `failed` при любом объёме сделанного. А бюджет
        живучести тратят именно ДЛИННЫЕ операции: многочасовая рассылка,
        попавшая под три деплоя Railway, успевает взять большую часть целей.
        Статус считает та же классификация, что и на остальных путях.
      * `result`. Операция закрывалась с result=NULL: ни бот, ни мини-апп не
        могли показать ни одной цифры — только текст «остановлена».
      * `infragram_operations_total`, событие `op_done`,
        `compliance_engine.record`. Счётчик `infragram_op_poisoned_total` у
        этого исхода был, но на общем графике исходов, в памяти организма и в
        подписанном аудит-трейле его не было вовсе.
      * слово владельцу. Про соседние случаи (флуд-пауза, занятый флот,
        возврат в очередь) ему пишут, а здесь операция просто исчезала из
        «выполняется». Это худший случай для молчания: сама она больше не
        стартует никогда.

    `source` — кто погасил ('startup' или 'watchdog'); нужен только логам.
    Строку берём из RETURNING того же UPDATE, поэтому гонки нет: мы дозакрываем
    то, что уже перевели в 'failed' сами, и условие `status='failed'` не даёт
    переписать чужой терминальный статус.
    """
    try:
        info = dict(row) if row else {}
    except (TypeError, ValueError):
        info = {}
    op_id = info.get("id")
    if not op_id:
        return
    op_id = int(op_id)
    owner_id = info.get("owner_id")
    op_type = info.get("op_type") or "unknown"
    params = info.get("params")
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except (ValueError, TypeError):
            params = None
    if not isinstance(params, dict):
        params = {}

    ok_n, failed_n = await _journal_counters(pool, op_id)
    status = op_status.classify_final(
        op_status.FAILED, ok=ok_n, failed=failed_n,
        done_items=info.get("done_items"), total_items=info.get("total_items"))
    # КАКОЙ ИМЕННО БЮДЖЕТ ИСЧЕРПАН (schema_v299). Их два: подряд идущие
    # воскрешения без продвижения и общий счёт воскрешений. Операция, которая
    # продвигалась и упёрлась во второй предел, не должна читать про себя «не
    # продвигалась»: именно это вранье и заставило переписать предел.
    _by_total = (
        int(info.get("revive_count") or 0) < _MAX_REVIVES
        and int(info.get("revive_total") or 0) >= _MAX_REVIVES_TOTAL
    )
    if _by_total:
        summary = (
            f"⚠️ Успело {ok_n}, операцию воскрешали {_times(_MAX_REVIVES_TOTAL)} "
            f"почти без движения — предел, остановлена"
        )
    else:
        summary = (
            f"⚠️ Успело {ok_n}, дальше операция {_times(_MAX_REVIVES)} прерывалась "
            f"и была остановлена"
            if ok_n else
            f"❌ Остановлена: {_times(_MAX_REVIVES)} прерывалась, не сделав ни одной цели"
        )
    result = _normalize_result(
        {"status": status, "ok": ok_n, "failed": failed_n,
         "reason": (_POISON_ERROR_TOTAL.format(n=_times(_MAX_REVIVES_TOTAL)) if _by_total
                    else _POISON_ERROR.format(n=_times(_MAX_REVIVES))),
         "summary": summary},
        op_type, 0.0)
    # Тот же случай, что у `_finish_cancelled_op`: строка УЖЕ терминальна
    # ('failed' поставил путь бюджета живучести), и эта запись дописывает ей
    # точный статус и цифры. Поэтому `_op_closed_by_us` здесь не подходит — он
    # охраняет переход В терминальный статус, а не обогащение закрытой строки.
    # Но цена потери та же, что разбирают докстринги `_finish_cancelled_op` и
    # `_watchdog_cancelled_orphans`: операция остаётся терминальной и ПУСТОЙ
    # (`result IS NULL`), владелец видит исход без единой цифры, и починить это
    # нечем — сторож сирот отмены трогает только 'cancelled'. Значит дверь с
    # повтором и счётчиком незаписанного финала.
    await _retrying_execute(
        pool,
        "UPDATE operation_queue SET status=$2, result=$3::jsonb, "
        "acct_wait_since=NULL WHERE id=$1 AND status='failed'",
        op_id, status, json.dumps(result, ensure_ascii=False),
        log_ctx=f"[poisoned_finish op={op_id}]",
        where="poisoned_finish",
        metric="infragram_op_close_write_failures_total",
        lost="итог остановленной по живучести операции не сохранён",
    )
    # Сообщение владельцу остаётся даже при потерянной записи, и это НЕ та же
    # ошибка, что у флуд-отсрочки. Там событие не состоялось, здесь состоялось:
    # операция действительно остановлена и действительно 'failed'. Цифры в
    # тексте взяты из журнала целей, а не из потерянной записи. Промолчать
    # значило бы оставить остановленную операцию без объяснения — хуже.
    log.error(
        "op_worker: op=%d op_type=%s → %s по бюджету живучести (%s, ok=%d failed=%d)",
        op_id, op_type, status, source, ok_n, failed_n)
    await _announce_op_outcome(
        pool, op_id, owner_id, op_type, params, status, ok_n, failed_n, summary)
    await _notify_owner_about_op(
        pool, bot, owner_id,
        (f"⚠️ <b>Операция #{op_id}</b> остановлена: её воскрешали "
         f"{_times(_MAX_REVIVES_TOTAL)}, и за все эти разы она почти не "
         f"сдвинулась ({ok_n} целей).\n\nЗапустите её заново — уже "
         f"отработанные цели повтор пропустит."
         if _by_total else
         f"⚠️ <b>Операция #{op_id}</b> остановлена: {ok_n} целей успело "
         f"отработать, дальше она {_times(_MAX_REVIVES)} прерывалась и не "
         f"продвигалась.\n\nЗапустите её заново — уже отработанные цели "
         f"повтор пропустит."
         if ok_n else
         f"❌ <b>Операция #{op_id}</b> остановлена: {_times(_MAX_REVIVES)} "
         f"подряд она прерывалась, не сделав ни одной цели.\n\nПроверьте "
         f"аккаунты и прокси — обычно причина там."),
        dedup_key=f"poisoned:{op_id}", op_id=op_id,
    )


# This is not a retry: retire the abandoned claim into its requested owner
# state, without treating the existing verdict/partial work as a new attempt.
_STALE_HEALTH_OWNER_INTENT = (
    "op_type IS NOT DISTINCT FROM 'check_accounts_health' "
    "AND (pause_requested IS TRUE OR requires_approval IS TRUE)"
)
_PARK_STALE_HEALTH_SQL = (
    "UPDATE operation_queue SET "
    "status=CASE WHEN requires_approval THEN 'waiting_approval' ELSE 'paused' END, "
    "started_at=NULL, claimed_by=NULL, acct_wait_since=NULL "
    # status='running' и снаружи: строка, ставшая терминальной между отбором
    # и записью, не воскресает (tests/test_op_cancel_and_shutdown.py).
    "WHERE status='running' "
    "AND id IN (SELECT id FROM operation_queue WHERE status='running' AND " + _STALE_HEALTH_OWNER_INTENT
)
_SKIP_HEALTH_OWNER_INTENT = " AND NOT (" + _STALE_HEALTH_OWNER_INTENT + ")"


async def _park_stale_health_owner_intent(pool, filter_sql: str, *args) -> None:
    # Scoped literals only. A locked request can wait, but must not stall
    # unrelated repairs. A failed parking pass never licenses legacy requeue.
    sql = _PARK_STALE_HEALTH_SQL + " AND " + filter_sql + " FOR UPDATE SKIP LOCKED)"
    await _maintenance_step(
        "park_stale_health_owner_intent",
        lambda: asyncio.wait_for(pool.execute(sql, *args), timeout=3.0),
    )


async def _reset_stale_running(pool: asyncpg.Pool, bot=None) -> None:
    """При старте воркера сбрасывает операции в статусе 'running' обратно в 'pending'.

    Нужно после SIGTERM/рестарта: операции могли оказаться в running-состоянии
    без реально работающей задачи. Сбрасываем их с очисткой started_at, чтобы
    они были подхвачены воркером заново.

    Воскрешение ОГРАНИЧЕНО _MAX_REVIVES: операция, которая роняет сам воркер,
    иначе поднималась бы после каждого рестарта вечно (см. _MAX_REVIVES).
    """
    # ALTER TABLE ... IF NOT EXISTS still waits for ACCESS EXCLUSIVE
    # before deciding it has no work. Do not queue that lock on every start
    # when the normal migration has already installed all recovery columns.
    if not await _queue_has_columns(
        pool, "revive_count", "revive_mark", "revive_total", "acct_wait_since", "pause_requested",
    ):
        await _ensure_revive_column(pool)
        await _ensure_acct_wait_column(pool)
        await _ensure_pause_requested_column(pool)
    # Сначала — исчерпавшие бюджет: честный терминальный статус вместо ещё
    # одного круга. Порядок важен: иначе тот же UPDATE ниже снова поднял бы их.
    # RETURNING: гашение атомарно одним UPDATE, но закрыть операцию до конца
    # (результат, подпись, слово владельцу) можно только по строкам — см.
    # _finish_poisoned_op.
    # Горизонтальный исполнитель: на старте лидер чинит только бесхозные и
    # операции умерших процессов — живые операции соседей (и свои, если
    # лидерство пришло не на старте процесса) не его.
    scope = "others" if sharded_mode() else None
    _scope_args: tuple = ()
    if scope is not None:
        _scope_args = (_WORKER_ID, float(_EXECUTOR_DEAD_S))
    await _park_stale_health_owner_intent(
        pool, _repair_scope_sql(scope, "$1", "$2"), *_scope_args,
    )
    # Recheck owner intent in both legacy writes: it may have changed after
    # the parking statement. A newly parked request can wait for the next sweep.
    poisoned_rows = await _safe_fetch(
        pool,
        """UPDATE operation_queue
           SET status = 'failed', finished_at = now(), started_at = NULL,
               -- Причина — по тому пределу, который исчерпан: продвигавшейся
               -- операции нельзя писать «не продвигалась».
               error_msg = COALESCE(error_msg,
                   CASE WHEN COALESCE(revive_count, 0) >= $1 THEN $2 ELSE $4 END)
           WHERE status = 'running'
             AND """ + _repair_scope_sql(scope, "$5", "$6") + _SKIP_HEALTH_OWNER_INTENT + """
             AND (COALESCE(revive_count, 0) >= $1
                  OR (COALESCE(revive_total, 0) >= $3
                      AND COALESCE(revive_mark, 0)
                          <= COALESCE(revive_total, 0)))
        RETURNING id, owner_id, op_type, params, done_items, total_items,
                  revive_count, revive_total""",
        _MAX_REVIVES,
        _POISON_ERROR.format(n=_times(_MAX_REVIVES)),
        _MAX_REVIVES_TOTAL,
        _POISON_ERROR_TOTAL.format(n=_times(_MAX_REVIVES_TOTAL)),
        *_scope_args,
        log_ctx="[reset_stale_poison]",
    )
    poisoned_n = len(poisoned_rows)
    if poisoned_n:
        log.error(
            "op_worker startup: %d operations exceeded revive budget (%d) → failed",
            poisoned_n, _MAX_REVIVES,
        )
        _reliability_metric("infragram_op_poisoned_total", poisoned_n, source="startup")
        for _poisoned in poisoned_rows:
            # В своей защите: этот цикл стоит ПЕРЕД общим возвратом зависших
            # операций в очередь, и исключение на одной строке отменяло
            # оживление ВСЕХ остальных — на старте процесса это значит, что
            # после падения воркера очередь не поднимается вовсе.
            await _maintenance_step(
                f"finish_poisoned_op:{(_poisoned or {}).get('id')}",
                lambda r=_poisoned: _finish_poisoned_op(
                    pool, r, source="startup", bot=bot))
    result = await _safe_execute(
            pool,
        # done_items=0: операцию подхватит воркер заново и исполнитель прогонит её
        # с нуля — без сброса счётчик копился бы поверх прошлого прогона (класс
        # «done>total»/«34/17», как и в _maybe_requeue).
        """UPDATE operation_queue
           SET status = 'pending', started_at = NULL,
               -- Новая попытка: накопленное ожидание флота к ней не
               -- относится, иначе первый же занятый флот закроет её словами
               -- «не дождались за N мин», где N — время с прошлого раза.
               acct_wait_since = NULL,
               -- ПРОДВИНУЛАСЬ — ЗНАЧИТ НЕ ЯДОВИТАЯ. Счётчик подряд идущих
               -- воскрешений без новой работы обнуляется, как только прогон
               -- сделал хоть одну цель сверх прошлой отметки; иначе деплой
               -- (а он на каждый пуш) гасил бы длинную честную операцию
               -- третьим перезапуском. Абсолютный счёт растёт всегда.
               revive_count = CASE
                   WHEN COALESCE(done_items, 0) > COALESCE(revive_mark, 0)
                   THEN 0 ELSE COALESCE(revive_count, 0) + 1 END,
               revive_total = COALESCE(revive_total, 0) + 1,
               revive_mark = GREATEST(COALESCE(revive_mark, 0),
                                      COALESCE(done_items, 0)),
               -- done_items=0 ПОСЛЕ отметки: исполнитель прогоняет операцию с
               -- нуля, а отметка помнит, до чего она дошла (иначе счётчик
               -- копился бы поверх прошлого прогона — класс «34/17»).
               done_items = 0,
               last_error = $1
           WHERE status = 'running'
             AND """ + _repair_scope_sql(scope, "$2", "$3") + _SKIP_HEALTH_OWNER_INTENT,
        _REVIVE_AFTER_RESTART,
        *_scope_args,
        log_ctx="[reset_stale_revive]",
    )
    # asyncpg возвращает строку вида "UPDATE N"
    try:
        count = int(str(result).split()[-1])
    except (ValueError, IndexError):
        count = 0
    if count:
        log.warning(
            "op_worker startup: reset %d stale 'running' operations → 'pending'",
            count,
        )
        _reliability_metric("infragram_op_revives_total", count, source="startup")
    else:
        log.info("op_worker startup: no stale running operations found")


# Запас поверх собственного потолка прогона, прежде чем считать операцию
# зависшей. Нужен, потому что потолок — это предел ОДНОГО прогона, и операция,
# подошедшая к нему вплотную, ещё не аварийная.
_STUCK_GRACE_S = 30 * 60


def stuck_after_s(op_type: str) -> int:
    """Сколько операция может идти, прежде чем её можно считать зависшей.

    Единственный источник правды для всех, кто решает «операция зависла».
    Решали это в четырёх местах и каждый по своему числу: 60 минут у сторожа
    воркера (он один исключал выполняющиеся операции), 3 часа у сторожа в
    account_monitor, 2 часа у советчика в infra_advisor. Потолок ОДНОГО прогона
    при этом 6 часов, поэтому две последние цифры были заведомо меньше
    разрешённого: сторож обрывал здоровый многочасовой инвайт на середине, а
    советчик рисовал владельцу «зависшие операции» на работе, которая шла как
    надо. Ложная тревога здесь дороже молчания: владелец отменяет живую
    операцию, а потом перестаёт верить и настоящим предупреждениям.
    """
    return _obus_reg.timeout_for(op_type, _OP_TIMEOUT_DEFAULT_S) + _STUCK_GRACE_S


async def active_op_ids() -> frozenset[int]:
    """Операции, которые ВЫПОЛНЯЮТСЯ в этом процессе прямо сейчас.

    Публичный вид на _active_op_ids для соседних подсистем. Нужен потому, что
    сторож зависших операций живёт не только здесь: в services/account_monitor
    есть свой, и он этого списка не спрашивал — то есть помечал провалившейся
    операцию, которая в ту же секунду исправно работала. Читать приватный
    список чужому модулю неудобно (нужен ещё и замок), поэтому доступ к нему
    один и правильный.
    """
    async with _active_lock:
        return frozenset(_active_op_ids)


async def _watchdog_stale(pool: asyncpg.Pool, bot=None) -> None:
    """Периодически сбрасывает 'running' операции, которые висят дольше N минут.

    Исключает операции, которые реально выполняются в памяти (_active_op_ids),
    чтобы не перезапустить strike/bulk-op пока первый прогон ещё идёт.

    При горизонтальном исполнителе — чьи операции чинить (`_repair_scope_sql`):
    лидер — свои, бесхозные и умерших процессов. Два особых прохода ставят
    режим через `_stale_mode` (сигнатура общая, её держат сторожа набора):
    `_watchdog_stale_mine` — только свои, `_sweep_dead_executor_ops` —
    операции умерших процессов без ожидания 60 минут.
    """
    scope, min_age_min, source = _stale_mode.get() or (
        ("leader" if sharded_mode() else None), None, "watchdog")
    _age = _STALE_RUNNING_TIMEOUT_MIN if min_age_min is None else int(min_age_min)
    _scope_args: tuple = ()
    if scope is not None:
        _scope_args = (_WORKER_ID, float(_EXECUTOR_DEAD_S))
    try:
        async with _active_lock:
            active_now: frozenset[int] = frozenset(_active_op_ids)

        active_ids_list = list(active_now) if active_now else None

        await _park_stale_health_owner_intent(
            pool,
            "started_at < now() - make_interval(mins => $1)"
            + " AND ($2::bigint[] IS NULL OR id != ALL($2::bigint[])) AND "
            + _repair_scope_sql(scope, "$3", "$4"),
            _age, active_ids_list, *_scope_args,
        )

        # Исчерпавшие бюджет живучести — в failed, а не на очередной круг.
        # Без этого операция, которая ВЕШАЕТ исполнителя (а не роняет его),
        # раз в 60 минут бесконечно забирала слот и аккаунты флота: сторож
        # исправно возвращал её в pending, воркер исправно подхватывал, и так
        # до ручного вмешательства владельца.
        # RETURNING — по той же причине, что и в _reset_stale_running:
        # дозакрыть операцию (результат, подпись, слово владельцу) можно только
        # по строкам, а гасить её обязан один атомарный UPDATE.
        poisoned_rows = await pool.fetch(
            """UPDATE operation_queue
                SET status = 'failed', finished_at = now(), started_at = NULL,
                    -- причина — по исчерпанному пределу, как на старте
                    error_msg = COALESCE(error_msg,
                        CASE WHEN COALESCE(revive_count, 0) >= $3
                             THEN $4 ELSE $6 END)
                WHERE status = 'running'
                  AND started_at < now() - make_interval(mins => $1)
                  AND ($2::bigint[] IS NULL OR id != ALL($2::bigint[]))
                  AND """ + _repair_scope_sql(scope, "$7", "$8") + _SKIP_HEALTH_OWNER_INTENT + """
                  AND (COALESCE(revive_count, 0) >= $3
                       OR (COALESCE(revive_total, 0) >= $5
                           AND COALESCE(revive_mark, 0)
                               <= COALESCE(revive_total, 0)))
             RETURNING id, owner_id, op_type, params, done_items, total_items,
                       revive_count, revive_total""",
            _age,
            active_ids_list,
            _MAX_REVIVES,
            _POISON_ERROR.format(n=_times(_MAX_REVIVES)),
            _MAX_REVIVES_TOTAL,
            _POISON_ERROR_TOTAL.format(n=_times(_MAX_REVIVES_TOTAL)),
            *_scope_args,
        )
        poisoned_n = len(poisoned_rows)
        if poisoned_n:
            log.error(
                "op_worker watchdog: %d hung ops exceeded revive budget (%d) → failed",
                poisoned_n, _MAX_REVIVES,
            )
            if source == "dead_executor":
                _reliability_metric("infragram_op_poisoned_total", poisoned_n, source="dead_executor")
            else:
                _reliability_metric("infragram_op_poisoned_total", poisoned_n, source="watchdog")
            for _poisoned in poisoned_rows:
                # В своей защите — по той же причине, что на старте: ниже
                # стоит общий возврат зависших операций в очередь, и одно
                # исключение здесь отменяло его на каждом круге.
                await _maintenance_step(
                    f"finish_poisoned_op:{(_poisoned or {}).get('id')}",
                    lambda r=_poisoned: _finish_poisoned_op(
                        pool, r, source=source, bot=bot))

        result = await pool.execute(
            # done_items=0 при пере-подхвате зависшей op — исполнитель прогоняет с
            # нуля, счётчик не должен копиться поверх прошлого (класс «done>total»).
            """UPDATE operation_queue
                SET status = 'pending', started_at = NULL,
                    -- та же причина, что в _reset_stale_running
                    acct_wait_since = NULL,
                    -- продвинулась — счётчик подряд идущих обнулён
                    revive_count = CASE
                        WHEN COALESCE(done_items, 0) > COALESCE(revive_mark, 0)
                        THEN 0 ELSE COALESCE(revive_count, 0) + 1 END,
                    revive_total = COALESCE(revive_total, 0) + 1,
                    revive_mark = GREATEST(COALESCE(revive_mark, 0),
                                           COALESCE(done_items, 0)),
                    done_items = 0,
                    last_error = $3
                WHERE status = 'running'
                  AND started_at < now() - make_interval(mins => $1)
                  AND ($2::bigint[] IS NULL OR id != ALL($2::bigint[]))
                  AND """ + _repair_scope_sql(scope, "$4", "$5") + _SKIP_HEALTH_OWNER_INTENT,
            _age,
            active_ids_list,
            (_REVIVE_AFTER_DEATH if source == "dead_executor"
             else _REVIVE_AFTER_SILENCE.format(mins=_STALE_RUNNING_TIMEOUT_MIN)),
            *_scope_args,
        )
        count = int((result or "UPDATE 0").split()[-1])
        if count:
            log.warning("op_worker watchdog: reset %d stale running ops → pending", count)
            if source == "dead_executor":
                _reliability_metric("infragram_op_revives_total", count, source="dead_executor")
            else:
                _reliability_metric("infragram_op_revives_total", count, source="watchdog")
    except Exception as e:
        log_exc_swallow(log, f"op_worker watchdog error: {e}")


async def _sweep_dead_executor_ops(pool: asyncpg.Pool, bot=None) -> None:
    """Горизонтальный исполнитель: вернуть в очередь операции умерших процессов.

    Процесс-исполнитель умер (OOM, SIGKILL, потеря узла) — его операции
    остаются 'running' с его worker_id в `claimed_by`. Ждать для них 60 минут
    общего сторожа незачем: смерть видна по хартбиту за _EXECUTOR_DEAD_S, а
    аренды его аккаунтов истекают сами (`_LEASE_TTL_S`). Бюджет живучести
    списывается как за падение — так и есть.
    """
    tok = _stale_mode.set(("dead", 0, "dead_executor"))
    try:
        await _watchdog_stale(pool, bot)
    finally:
        _stale_mode.reset(tok)


async def _watchdog_stale_mine(pool: asyncpg.Pool, bot=None) -> None:
    """Сторож зависших исполнителя без лидерства: только свои операции."""
    tok = _stale_mode.set(("mine", None, "watchdog"))
    try:
        await _watchdog_stale(pool, bot)
    finally:
        _stale_mode.reset(tok)


# ── Остановки владельца, которые не ждут конца прохода ──────────────────────
#
# Отмена, пауза и снятие аккаунта — разные кнопки, но у них одна беда: всё, что
# умел исполнитель, — ДОЧИТАТЬ свою строку и выйти сам. Отмена так и работает
# (каждый цикл реальных действий спрашивает `_is_cancelled`), а пауза идущей
# операции не работала вовсе: намерение запоминалось в `pause_requested` и
# применялось, только когда проход кончался сам — то есть после всей работы,
# которую владелец и хотел приостановить. Снять один аккаунт с идущей операции
# было нельзя совсем.
#
# Остановить проход на ходу безопасно ровно так же, как это делает деплой:
# задача операции снимается (`task.cancel()`), её finally отпускает аккаунты,
# а строка возвращается в очередь с нетронутым бюджетом живучести. На этом
# держится каждая плановая остановка процесса (`shutdown`), и все исполнители
# идемпотентны именно на такой обрыв: цель отмечается ДО действия, повторный
# проход пропускает сделанное по журналу (`completed_targets`, сторож
# test_every_mutating_executor_is_idempotent). Разница с деплоем одна — куда
# возвращается строка: на паузе в 'paused', после снятия аккаунта в 'pending'.
#
# Рассылки ботом — исключение: их работа живёт в ОТДЕЛЬНЫХ задачах
# (`broadcaster.start`), снятие задачи операции их не останавливает, а
# остановка самой рассылки пишет ей терминальный статус. Для них пауза
# по-прежнему применяется на конце прохода, и ручка паузы говорит это прямо.
PAUSE_AT_PASS_END_OPS = op_status.PAUSE_AT_PASS_END_OPS
# Отмена — сигнал исполнителю, и он обязан ответить сам: так итог честный
# («успело N»). Но если за этот срок задача всё ещё жива (сидит в сетевом
# ожидании, исполнитель без проверки отмены в этом месте), её снимаем силой:
# «Остановлена» не должно висеть на аккаунтах, которые ещё работают.
_CANCEL_HARD_STOP_S = 90
# Сколько ждать, пока снятая задача развернёт свои finally, прежде чем
# записать новый статус строки.
_INTERRUPT_SETTLE_S = 30
# Операции, проход которых сейчас останавливается по кнопке владельца, и
# почему: 'pause' | 'accounts' | 'cancel'. Защищает от второго снятия той же
# задачи на следующем круге, пока первое ещё разворачивается.
_owner_interrupts: dict[int, str] = {}
# Ссылки на задачи доводки: без них create_task отдаёт задачу сборщику мусора.
_owner_interrupt_tasks: set = set()

OWNER_PAUSED_NOTE = (
    "Приостановлена владельцем на ходу. Уже сделанное сохранено — после "
    "«Продолжить» операция пойдёт с того же места.")
ACCOUNTS_STOPPED_NOTE = (
    "Владелец снял аккаунты с операции — она продолжается без них.")


def _as_id_list(raw) -> list[int]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return []
    out: list[int] = []
    for x in (raw or []) if isinstance(raw, (list, tuple)) else []:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            continue
    return out


async def _enforce_owner_stops(pool: asyncpg.Pool) -> dict:
    """Остановить идущие проходы, которые владелец велел остановить.

    Смотрим только операции ЭТОГО процесса: чужую задачу снять нечем, её
    остановит её же процесс тем же шагом. Возвращает {причина: [op_id]} — для
    лога и тестов. Сбой чтения — ничего не трогаем: блип базы не повод рвать
    живую работу.
    """
    async with _active_lock:
        active = sorted(_active_op_ids)
        tasks = {t.get_name(): t for t in _active_op_tasks if not t.done()}
    if not active:
        return {}
    try:
        rows = await pool.fetch(
            """SELECT id, status, op_type,
                      COALESCE(pause_requested, FALSE) AS pause_requested,
                      COALESCE(params->>'restart_pass', '') AS restart_pass,
                      EXTRACT(EPOCH FROM (now() - finished_at)) AS stopped_for_s
                 FROM operation_queue WHERE id = ANY($1::bigint[])""",
            [int(i) for i in active])
    except Exception as e:
        log_exc_swallow(log, f"op_worker: чтение остановок владельца: {e}")
        return {}
    done: dict[str, list[int]] = {}
    for r in rows:
        op_id = int(r["id"])
        if op_id in _owner_interrupts:
            continue
        status = str(r["status"] or "")
        reason = None
        if status == op_status.CANCELLED:
            try:
                waited = float(r["stopped_for_s"] or 0.0)
            except (TypeError, ValueError):
                waited = 0.0
            if waited >= _CANCEL_HARD_STOP_S:
                reason = "cancel"
        elif status == op_status.RUNNING and r["pause_requested"] \
                and str(r["op_type"]) not in PAUSE_AT_PASS_END_OPS:
            reason = "pause"
        elif status == op_status.RUNNING and r["restart_pass"] == "true":
            reason = "accounts"
        if reason is None:
            continue
        task = tasks.get(f"op:{op_id}")
        if task is None:
            continue
        _owner_interrupts[op_id] = reason
        log.warning("op_worker: op=%d — останавливаю проход по кнопке владельца "
                    "(%s)", op_id, reason)
        # Preserve an already-running async finally when safety stops overlap.
        if task not in _op_awaiting_child_cleanup:
            task.cancel()
        settle = asyncio.create_task(
            _settle_owner_interrupt(pool, op_id, task, reason),
            name=f"op-interrupt:{op_id}")
        _owner_interrupt_tasks.add(settle)
        settle.add_done_callback(_owner_interrupt_tasks.discard)
        done.setdefault(reason, []).append(op_id)
        _reliability_metric("infragram_owner_interrupts_total", reason=reason)
    return done


async def _settle_owner_interrupt(
    pool: asyncpg.Pool, op_id: int, task: "asyncio.Task | None", reason: str,
    *, owner_id: int | None = None,
) -> None:
    """Дождаться, пока снятая задача развернётся, и записать новый статус.

    task=None означает, что исполнитель уже вернул cooperative paused:
    ждать нечего, а сохранённый им прогресс обнулять нельзя. owner_id ограждает
    этот вход тем же владельцем, которому принадлежит исполняемая операция.

    Статус пишется ТОЛЬКО после того, как задача кончилась: «Приостановлена» —
    это подтверждение исполнителя, а не намерение. Условие `status='running'`
    не даёт переписать исход, который проход успел записать сам (доиграл до
    конца, пока его снимали) или который поставил владелец (отменил на паузе).
    Отмену не пишем вовсе: статус уже стоит, итог по журналу допишет
    `_watchdog_cancelled_orphans` — единственная дверь закрытия отмены.
    """
    try:
        try:
            if task is not None:
                await asyncio.wait([task], timeout=_INTERRUPT_SETTLE_S)
        except Exception:
            pass
        _cancel_cache.pop(op_id, None)
        if reason == "pause":
            await _retrying_execute(
                pool,
                # Владелец мог успеть передумать («Продолжить» на
                # приостанавливающейся снимает pause_requested), а задача уже
                # снята: тогда строка уходит в очередь, а не в паузу и не
                # остаётся 'running' без исполнителя до сторожа зависших.
                "UPDATE operation_queue SET "
                "status = CASE WHEN pause_requested THEN 'paused' "
                "              ELSE 'pending' END, "
                "last_error = CASE WHEN pause_requested THEN $2 "
                "                  ELSE last_error END, "
                "pause_requested=FALSE, started_at=NULL, "
                + ("done_items=0, " if task is not None else "")
                + "acct_wait_since=NULL "
                "WHERE id=$1 AND status='running' "
                "AND ($3::bigint IS NULL OR owner_id=$3)",
                op_id, OWNER_PAUSED_NOTE, owner_id,
                log_ctx=f"[owner_pause op={op_id}]", where="owner_pause",
                lost="пауза владельца не записалась — операция осталась "
                     "'running' и вернётся в очередь сторожем зависших",
            )
        elif reason == "accounts":
            await _retrying_execute(
                pool,
                "UPDATE operation_queue SET status='pending', started_at=NULL, "
                "done_items=0, acct_wait_since=NULL, last_error=$2, "
                "params = COALESCE(params, '{}'::jsonb) - 'restart_pass' "
                "WHERE id=$1 AND status='running'",
                op_id, ACCOUNTS_STOPPED_NOTE,
                log_ctx=f"[owner_accounts op={op_id}]", where="owner_accounts",
                lost="перезапуск без снятых аккаунтов не записался — операция "
                     "осталась 'running' и вернётся в очередь сторожем",
            )
    except Exception as e:
        log_exc_swallow(log, f"op_worker: доводка остановки op={op_id}: {e}")
    finally:
        _owner_interrupts.pop(op_id, None)


async def _owner_stopped_accounts(op_id: "int | None") -> set[int]:
    """Аккаунты, которые владелец снял с операции. Пусто — если не снимал.

    Читается при КАЖДОМ захвате: снятие может прийти, пока операция ждёт в
    очереди, а проход, взявший аккаунт раньше, перезапускается шагом
    `_enforce_owner_stops`. Сбой чтения — пустое множество (fail-open): захват
    не должен падать из-за блипа базы, а снятый аккаунт, если всё же взят,
    снимет тот же шаг на следующем круге.
    """
    if op_id is None or not _db_pool:
        return set()
    try:
        raw = await _db_pool.fetchval(
            "SELECT params->'stopped_account_ids' FROM operation_queue "
            "WHERE id=$1", int(op_id))
    except Exception:
        return set()
    return set(_as_id_list(raw))


async def _fence_lost_ops(pool: asyncpg.Pool) -> list[int]:
    """Погасить свои задачи, чьи операции уже числятся за другим процессом.

    Так бывает, только если этот процесс посчитали умершим: цикл событий
    стоял дольше _EXECUTOR_DEAD_S, хартбит молчал, лидер вернул операцию в
    очередь, и её взял другой исполнитель. Наша задача про это не знает и
    продолжила бы те же реальные действия вторым прогоном. Гасим её тем же
    способом, что и при сдаче аренды (`_stand_down_after_lease_loss`): отмена
    задачи, её finally отпускает свои аккаунты.

    Возвращает id погашенных операций. Сбой запроса — ничего не гасим: блип
    базы не повод останавливать живую работу.
    """
    async with _active_lock:
        active = sorted(_active_op_ids)
        tasks = {t.get_name(): t for t in _active_op_tasks if not t.done()}
    if not active:
        return []
    try:
        rows = await pool.fetch(
            "SELECT id FROM operation_queue WHERE id = ANY($1::int[]) "
            "AND status = 'running' AND claimed_by IS DISTINCT FROM $2",
            active, _WORKER_ID)
    except Exception as e:
        log_exc_swallow(log, f"op_worker: проверка хозяина операций: {e}")
        return []
    lost = [int(r["id"]) for r in rows]
    for op_id in lost:
        t = tasks.get(f"op:{op_id}")
        if t is not None and not t.done() and t not in _op_awaiting_child_cleanup:
            t.cancel()
    if lost:
        log.error(
            "op_worker: операции %s уже выполняет другой процесс (этот считали "
            "умершим — цикл событий стоял) — свои задачи по ним погашены, "
            "чтобы не было второго прогона.", lost)
        _reliability_metric("infragram_executor_fenced_ops_total", len(lost))
    return lost


# Сколько ждать, прежде чем считать отменённую операцию брошенной. Запас нужен
# на одну гонку: поллер выбирает строку из очереди ДО того, как запишет op_id в
# `_active_op_ids`, и отмена, попавшая ровно в эту щель, уборщику активной не
# видна. Без запаса её итог объявился бы дважды — здесь и секундой позже самим
# исполнителем.
_CANCEL_ORPHAN_GRACE_MIN = 2
# Потолок на круг: уборка — не главное дело цикла, а после долгого простоя
# таких операций может накопиться сколько угодно.
_CANCEL_ORPHAN_BATCH = 50
_CANCEL_ORPHAN_PASS_S = 4.0


@dataclass
class _CancelOrphanScan:
    after_id: int = 0


async def _watchdog_cancelled_orphans(
    pool: asyncpg.Pool, bot=None, *, scan: _CancelOrphanScan | None = None,
) -> int:
    """Дописать итог отменённым операциям, которых больше никто не закроет.

    ПОЧЕМУ ТАКИЕ ВООБЩЕ ЕСТЬ. Отмена ходит одной дверью (`operation_bus.cancel`),
    и дверь делит работу: ОЖИДАЮЩУЮ операцию закрывает сама, а ЗАПУЩЕННУЮ
    сознательно оставляет исполнителю — тот увидит 'cancelled' и позовёт
    `_finish_cancelled_op`. Допущение верное, но держится только пока процесс
    жив. Railway шлёт SIGTERM на каждом деплое, а исполнитель может в этот
    момент сидеть во флуд-паузе и до проверки отмены не дойти. Тогда операция
    остаётся терминальной и ПУСТОЙ: `result IS NULL`.

    Цена пустого итога — та же, что разбирает докстринг `_finish_cancelled_op`:
    владелец видит «Отменено» без единой цифры, хотя часть целей отработана, и
    именно по этой цифре решает, продолжать ли и с какого места; исхода нет на
    графике; в подписанном аудит-трейле операции нет; память организма не
    узнала об отмене. И починить это нечем: `_reset_stale_running` при старте и
    сторож зависших трогают только 'running', то есть ни рестарт, ни время
    такую операцию не чинят.

    КОГО НЕ ТРОГАЕМ. Активные в этом процессе (`_active_op_ids`) — тот же
    критерий, по которому их щадят оба сторожа зависших: их закроет сам
    исполнитель. Отменённые только что — см. `_CANCEL_ORPHAN_GRACE_MIN`. Уже
    имеющие `result` — иначе исход объявлялся бы заново на каждом круге.

    Закрываем единственной дверью закрытия отмены (`_finish_cancelled_op`):
    она пишет статус, результат, метрику, аудит и событие шины. Своего UPDATE
    здесь нет намеренно — ровно на самодельных закрытиях и терялась половина
    итога. Отдельного сообщения владельцу не посылаем: об отмене он уже знает,
    он её и нажал.

    Возвращает число закрытых операций. Никогда не бросает.
    """
    closed = 0
    scope = "leader" if sharded_mode() else None
    try:
        async with _active_lock:
            active_now: frozenset[int] = frozenset(_active_op_ids)
        rows = await _safe_fetch(
            pool,
            """SELECT id, owner_id, op_type, params, started_at, finished_at, claimed_by
                 FROM operation_queue
                WHERE status = 'cancelled'
                  AND result IS NULL
                  AND finished_at < now() - make_interval(mins => $1::int)
                  AND ($2::bigint[] IS NULL OR id != ALL($2::bigint[]))
                  AND id > $4
                  -- горизонтальный исполнитель: отмену, которую сворачивает
                  -- живой сосед, закроет он сам
                  AND """ + _repair_scope_sql(scope, "$5", "$6") + """
                ORDER BY id
                LIMIT $3::int""",
            _CANCEL_ORPHAN_GRACE_MIN,
            (list(active_now) or None),
            _CANCEL_ORPHAN_BATCH,
            scan.after_id if scan is not None else 0,
            *((_WORKER_ID, float(_EXECUTOR_DEAD_S)) if scope is not None else ()),
            log_ctx="[watchdog_cancel_orphans]",
        )
        # Advance even past unavailable proof so one old damaged batch
        # cannot prevent later valid receipts from ever being examined.
        visited = 0
        deadline = time.monotonic() + _CANCEL_ORPHAN_PASS_S
        for row in rows:
            if scan is not None and visited and time.monotonic() >= deadline:
                break
            op_id = int(row["id"])
            visited += 1
            if scan is not None:
                scan.after_id = op_id
            try:
                raw_params = row["params"]
                params = raw_params
                if isinstance(params, str):
                    try:
                        params = json.loads(params)
                    except (ValueError, TypeError):
                        params = None
                if not isinstance(params, dict):
                    params = {}
                owner_id = int(row["owner_id"])
                family_evidence: list[dict] = []
                ok_n, failed_n = await _journal_counters(
                    pool, op_id, recovery_owner_id=owner_id, terminal_cancelled=True,
                    family_evidence=family_evidence,
                )
                # Длительность по отметкам очереди: своих счётчиков у брошенной
                # операции нет вовсе — её исполнителя уже нет в живых.
                started, finished = row["started_at"], row["finished_at"]
                duration_s = 0.0
                if started is not None and finished is not None:
                    try:
                        duration_s = max(
                            0.0, (finished - started).total_seconds())
                    except (TypeError, AttributeError):
                        duration_s = 0.0
                summary = (
                    f"🚫 Отменена на ходу, успело {ok_n}" if ok_n
                    else "🚫 Отменена на ходу. В журнале нет подтверждённых успехов")
                if await _finish_cancelled_op(
                    pool, op_id, owner_id,
                    str(row["op_type"] or "unknown"), params,
                    {"status": op_status.CANCELLED, "ok": ok_n,
                     "failed": failed_n, "total": ok_n + failed_n,
                     "summary": summary},
                    duration_s, orphan_snapshot=(
                        finished, started, row["claimed_by"],
                        raw_params if isinstance(raw_params, str) or raw_params is None else json.dumps(raw_params),
                    ), family_evidence=family_evidence,
                ):
                    closed += 1
            except Exception:
                log_exc_swallow(
                    log, f"op_worker: итог брошенной отмены op={op_id}")
        if scan is not None and visited == len(rows) < _CANCEL_ORPHAN_BATCH:
            scan.after_id = 0
        if closed:
            log.warning(
                "op_worker watchdog: дописан итог %d отменённым операциям, "
                "закрыть которые было некому (воркер умер между отменой и "
                "сворачиванием исполнителя)", closed)
            _reliability_metric(
                "infragram_op_cancel_orphans_closed_total", closed)
    except Exception as e:
        log_exc_swallow(log, f"op_worker cancel-orphan watchdog error: {e}")
    return closed


# Окно, в котором сторож берётся продолжать оборвавшуюся цепочку расписания.
# Снизу — чтобы не обгонять нормальный путь (продление идёт сразу после записи
# статуса); сверху — размером с перерыв: цепочку, оборвавшуюся сутки назад,
# продолжать вслепую уже нельзя, владелец мог давно всё поменять.
_RECURRING_REPAIR_MIN_AGE_MIN = 5
_RECURRING_REPAIR_MAX_AGE_H = 6
_RECURRING_REPAIR_BATCH = 20


async def _watchdog_recurring_chain(pool: asyncpg.Pool, bot: Bot) -> int:
    """Продолжить расписание, оборвавшееся на закрытии круга. Возвращает число.

    ПОЧЕМУ ОБРЫВ ВОЗМОЖЕН. Порядок на пути завершения такой: сперва
    терминальный статус круга, потом объявление исхода, и только потом
    продление (`_reschedule_recurring`). Порядок правильный — продление идёт
    через шину, то есть через предохранитель и гейт тарифа, и делать это до
    закрытия круга нельзя. Но между двумя записями есть зазор, а SIGTERM на
    Railway приходит когда угодно: круг закрыт, следующий не поставлен, и
    закрытую операцию больше никто не смотрит. Расписание умирало НАВСЕГДА, и
    владелец узнавал об этом по тишине в канале — тот же исход, про который
    докстринг `_reschedule_recurring` говорит «хуже всего, что владелец об
    этом не узнавал», только причина другая и не закрытая.

    КАК ОТЛИЧИТЬ ОБРЫВ ОТ ЗДОРОВОЙ ЦЕПОЧКИ. Продление ставит на закрытом круге
    отметку `recurring_next_op`. Нет отметки — продления не было. Этого мало:
    круги, закрытые ДО появления отметки, её тоже не имеют, а продолжены были.
    Поэтому второе условие: у владельца не должно остаться ни одного живого
    круга этой же цепочки (сверяем по метке, с которой расписание и живёт).
    Сомнение всегда трактуется в пользу «не трогать»: лишний круг автопостинга
    — это второй пост в канал, то есть именно то, чего избегаем.

    Продолжаем ЧЕРЕЗ `_reschedule_recurring`, а не своим INSERT: все защиты
    (allowlist типов, repeat_count, счётчик неудач подряд, предохранитель,
    тариф) остаются на месте. Если продление не состоялось и после этого
    (тип не из списка, повторы исчерпаны, предохранитель), ставим отметку 0 —
    иначе сторож брался бы за один и тот же круг каждые пять минут.
    """
    repaired = 0
    try:
        rows = await _safe_fetch(
            pool,
            f"""SELECT id, owner_id, op_type, params, status,
                      regexp_replace(COALESCE(label, ''), ' ↻$', '') AS base_label
                 FROM operation_queue
                WHERE status IN {op_status.sql_terminal_list()}
                  AND status <> 'cancelled'
                  AND finished_at IS NOT NULL
                  AND finished_at < now() - make_interval(mins => $1::int)
                  AND finished_at > now() - make_interval(hours => $2::int)
                  AND COALESCE((params->>'repeat_interval_min')::int, 0) > 0
                  AND params->>'recurring_next_op' IS NULL
                  AND result->>'recurring_stop_reason' IS NULL
                ORDER BY finished_at
                LIMIT $3::int""",
            _RECURRING_REPAIR_MIN_AGE_MIN,
            _RECURRING_REPAIR_MAX_AGE_H,
            _RECURRING_REPAIR_BATCH,
            log_ctx="[watchdog_recurring_chain]",
        )
        for row in rows:
            op_id = int(row["id"])
            params = row["params"]
            if isinstance(params, str):
                try:
                    params = json.loads(params)
                except (ValueError, TypeError):
                    params = None
            if not isinstance(params, dict):
                continue
            # Живой круг этой же цепочки = расписание не оборвано. И ЛЮБОЙ
            # БОЛЕЕ ПОЗДНИЙ круг — тоже, в каком бы статусе он ни был: значит
            # продление было, а отметка на этом круге просто не записалась
            # (её пишет `_safe_execute`, который на сбое молчит). Раньше
            # проверялись только живые, и цепочка, чей следующий круг
            # владелец ОТМЕНИЛ, выглядела «оборванной на закрытии» — сторож
            # заводил новый круг, и отменённый автопостинг возвращался сам.
            # Сомнение — в пользу «не трогать» (см. докстринг).
            # Прямой запрос, а не _safe_fetchval: тот отдаёт None и на «нет
            # строк», и на сбой базы, а здесь сбой обязан значить «не трогать»
            # — цена ошибки второй пост в канал.
            try:
                alive = await pool.fetchval(
                    f"""SELECT 1 FROM operation_queue
                         WHERE owner_id = $1 AND op_type = $2
                           AND (status NOT IN {op_status.sql_terminal_list()}
                                OR id > $4)
                           AND regexp_replace(COALESCE(label, ''), ' ↻$', '') = $3
                         LIMIT 1""",
                    int(row["owner_id"]), str(row["op_type"]),
                    row["base_label"], op_id)
            except Exception as _ae:
                log_exc_swallow(log, f"recurring_chain_alive op={op_id}: {_ae}")
                continue
            if alive:
                continue
            log.warning(
                "op_worker: расписание op=%d оборвалось на закрытии круга "
                "(следующий круг не поставлен) — продолжаю", op_id)
            await _reschedule_recurring(
                pool, bot, op_id, int(row["owner_id"]), str(row["op_type"]),
                params,
                productive=op_status.is_productive(str(row["status"])),
                why="перерыв в работе воркера на закрытии круга",
            )
            placed = await _safe_fetchval(
                pool,
                "SELECT params->>'recurring_next_op' FROM operation_queue WHERE id=$1",
                op_id, log_ctx=f"[recurring_chain_check op={op_id}]")
            if placed:
                repaired += 1
            else:
                # Продления не будет (тип, повторы, предохранитель, тариф) —
                # помечаем, чтобы не возвращаться к этому кругу каждые 5 минут.
                await _safe_execute(
                    pool,
                    "UPDATE operation_queue "
                    "   SET params = jsonb_set(COALESCE(params, '{}'::jsonb), "
                    "                          '{recurring_next_op}', to_jsonb(0)) "
                    " WHERE id = $1",
                    op_id, log_ctx=f"[recurring_chain_giveup op={op_id}]")
        if repaired:
            _reliability_metric("infragram_recurring_chains_repaired_total", repaired)
    except Exception as e:
        log_exc_swallow(log, f"op_worker recurring-chain watchdog error: {e}")
    return repaired


async def _reconcile_in_operation(pool: asyncpg.Pool) -> None:
    """Снять залипший in_operation=TRUE с аккаунтов, которые НЕ держит ни одна
    живая операция (in-memory _accounts_in_use — источник истины).

    Зачем: множество подсистем (warmup, ghost, health, proxy-rotation, monitor)
    фильтруют `in_operation=FALSE`. Если операция умерла/была сброшена сторожем,
    её DB-флаг мог остаться TRUE — аккаунт становится «зомби»: молча выпадает из
    прогрева/призрака/ротации до полного рестарта. Реконсилер лечит это без
    рестарта: чистит флаг там, где память говорит «свободен».

    ПАМЯТЬ ЭТОГО ПРОЦЕССА — НЕ ПОЛНАЯ КАРТИНА. Раньше здесь стоял ровно такой
    вывод, и запрос снимал флаг со всего, чего нет в `_accounts_in_use`. Пока
    процесс один, это верно; со второй репликой (роль web + worker штатно
    разносится) реконсилер видит своё множество и отбирает сессии, которые
    прямо сейчас держит сосед — то есть ведёт ровно к AUTH_KEY_DUPLICATED, от
    которого аренда и защищает. `_db_release` это давно учитывает, реконсилер —
    нет, хотя пишет в ту же колонку.

    Поэтому чистим только то, за что никто живой не отвечает: свою аренду
    (наш зомби-флаг), истёкшую и отсутствующую (legacy-строки до миграции
    аренды). Чужую живую аренду не трогаем — тот же предикат, что на старте в
    reset_stale_in_operation.
    """
    try:
        async with _daily_lease_snapshot_gate:
            async with _accounts_lock:
                held = [int(a) for a in _accounts_in_use]
            result = await pool.execute(
                "UPDATE tg_accounts SET in_operation=FALSE, "
                "       op_lease_until=NULL, op_lease_owner=NULL "
                "WHERE COALESCE(in_operation, FALSE)=TRUE "
                "  AND ($1::int[] IS NULL OR id <> ALL($1::int[])) "
                "  AND (op_lease_owner = $2 OR op_lease_owner IS NULL "
                "       OR op_lease_until IS NULL OR op_lease_until < now())",
                held or None, _WORKER_ID,
            )
        freed = int((result or "UPDATE 0").split()[-1])
        if freed:
            log.warning(
                "op_worker reconcile: freed %d zombie in_operation flags "
                "(no live op held them)", freed)
    except Exception as e:
        log_exc_swallow(log, f"op_worker reconcile error: {e}")


# Алертинг о застрявших операциях (наблюдаемость очереди).
_STUCK_PENDING_MIN = 15   # pending дольше N минут = очередь не разбирается
_LONG_RUNNING_MIN = 45    # running дольше N минут = вероятно завис (до reset на 60)
# Как часто можно повторить алерт про ОДНУ застрявшую операцию одному админу.
# Было in-memory множество `_alerted_stuck_ops`, и у него было три беды:
# множество жило в памяти процесса (деплой — и админам приходит тот же список
# заново, а деплой это ровно тот момент, когда операции и застревают); при
# переполнении оно чистилось ЦЕЛИКОМ, то есть на следующем тике «свежими»
# становились все ранее объявленные операции сразу; и операция помечалась
# объявленной ДО отправки, поэтому пустой список админов или ошибка доставки
# теряли алерт навсегда. Персистентное окно решает все три: повтор не приходит
# внутри окна, переживает рестарт, а потерянный алерт вернётся, пока операция
# ещё застрявшая.
_STUCK_ALERT_REPEAT_S = 6 * 3600
# Сколько часов операцию можно откладывать, прежде чем это перестанет быть
# штатным ожиданием. Порог выше самой длинной штатной паузы Telegram (PeerFlood
# откладывает на 48 часов), иначе вернулся бы ровно тот ложный алерт, от
# которого уходило условие `scheduled_for <= now()` ниже.
_POSTPONED_TOO_LONG_H = 72


async def _watchdog_alerts(pool: asyncpg.Pool, bot: Bot) -> None:
    """Детектирует застрявшие операции и шлёт разовый алерт админам.

    - pending > _STUCK_PENDING_MIN: очередь не разбирается (перегруз/неизвестный op_type)
    - running > _LONG_RUNNING_MIN: вероятно завис (приближается к авто-reset)
    - откладываемая > _POSTPONED_TOO_LONG_H: срок переносят, работа не идёт
    Повтор про одну операцию одному админу — не чаще
    _STUCK_ALERT_REPEAT_S, и это окно переживает рестарт процесса.

    ТРЕТИЙ КЛАСС — ПРОБЕЛ ПЕРВЫХ ДВУХ. Отложенные операции исключены из
    «ожидает» намеренно (условие `scheduled_for <= now()` ниже): ждать своего
    срока — штатно. Но тем же полем пользуются ВСЕ пути откладывания —
    флуд-пауза (`_defer_op_for_flood`, до 48 часов), повтор после ошибки,
    пауза предохранителя, — и каждый переносит срок вперёд. Значит операция,
    которую откладывают снова и снова, под критерий «застряла» не попадает
    НИКОГДА: сколько бы суток она ни висела, её срок всегда в будущем.
    Владельцу об этом говорят один раз, при первом откладывании; дальше
    тишина, хотя работа не идёт.

    Своё законное ожидание от нашего откладывания отличает причина: срок,
    выбранный ВЛАДЕЛЬЦЕМ («запусти в пятницу»), ставится при постановке и
    приходит без `last_error`; срок, который перенесли мы, всегда приходит с
    причиной. Поэтому операция владельца, запланированная на месяц вперёд, не
    объявляется, а наша, откладываемая четвёртые сутки, — объявляется, и
    вместе с причиной: «застряла» без причины — это повод отменить и запустить
    заново, то есть добрать ограничений.
    """
    try:
        rows = await pool.fetch(
            f"""SELECT id, op_type, status, owner_id,
                      -- Причина — общим выражением по ОБЕИМ колонкам:
                      -- `last_error` в одиночку делал алерт слепым на
                      -- терминальную причину из `error_msg` (стережёт
                      -- tests/test_operation_reason_is_shown_everywhere).
                      {op_status.sql_error_reason()} AS reason,
                      (scheduled_for IS NOT NULL AND scheduled_for > now())
                          AS postponed,
                      EXTRACT(EPOCH FROM (now() - COALESCE(started_at, created_at)))/60 AS age_min
               FROM operation_queue
               WHERE (status='pending'
                        AND created_at < now() - make_interval(mins => $1)
                        -- Отложенные операции (напр. инвайт «продолжим завтра»,
                        -- повтор после cooldown) ЖДУТ scheduled_for и НЕ застряли.
                        -- Поллер их тоже пропускает (scheduled_for <= now()); без
                        -- этого условия каждая продолжающаяся операция сыпала
                        -- ложным алертом «застряла» админам (с чужими owner_id).
                        AND (scheduled_for IS NULL OR scheduled_for <= now()))
                  OR (status='running'  AND started_at < now() - make_interval(mins => $2))
                  -- Третий класс: срок переносим МЫ, и уже сутками (см. докстринг).
                  OR (status NOT IN {op_status.sql_terminal_list()}
                        AND created_at < now() - make_interval(hours => $3)
                        AND scheduled_for > now()
                        -- Та же причина, что и в выборке: по одной колонке
                        -- третий класс пропускал операции, у которых причина
                        -- легла в error_msg.
                        AND {op_status.sql_error_reason()} IS NOT NULL)
               ORDER BY age_min DESC
               LIMIT 20""",
            _STUCK_PENDING_MIN, _LONG_RUNNING_MIN, _POSTPONED_TOO_LONG_H,
        )
    except Exception as e:
        log_exc_swallow(log, f"op_worker alerts query error: {e}")
        return

    # Активно исполняющиеся в этом процессе running-операции НЕ застряли: они живут
    # в _active_op_ids — тот же критерий, по которому _watchdog_stale их НЕ сбрасывает.
    # Без этой отсечки здоровый долгий mass_invite (пейсинг часами, чтобы не ловить
    # баны) метился «застрял», и админу уходил ложный алерт с чужим owner_id и
    # угрозой «running зависло → будет авто-сброшено» — хотя сброса не будет
    # (операция активна). Тот же класс, что уже закрытый ложняк по отложенным
    # pending: сообщаем только о реально брошенных running (сирота после падения
    # воркера), которые вотчдог и правда сбросит.
    async with _active_lock:
        active_now: frozenset[int] = frozenset(_active_op_ids)
    rows = [
        r for r in rows
        if not (r["status"] == "running" and int(r["id"]) in active_now)
    ]

    if not rows:
        return
    log.warning("op_worker: %d stuck operations detected: %s",
                len(rows), [(int(r["id"]), r["status"]) for r in rows])

    try:
        from bot.utils.subscription import platform_alert_recipients
        admin_ids = await platform_alert_recipients(pool)
    except Exception:
        log.debug('platform_alert_recipients fallback: returning empty set')
        admin_ids = set()
    if not admin_ids:
        # Список админов пуст — алерт НЕ помечаем объявленным: иначе он
        # потерялся бы навсегда, хотя никому не ушёл.
        return

    for aid in admin_ids:
        # Окно у каждого админа своё: админ, которому доставка не удалась,
        # получит алерт на следующем круге, а не потеряет его из-за соседа.
        new_rows = []
        for r in rows:
            try:
                if await db.notify_dedup_ok(
                    pool, aid, f"op-stuck-alert:{int(r['id'])}",
                    _STUCK_ALERT_REPEAT_S):
                    new_rows.append(r)
            except Exception:
                # Fail-open: сбой анти-повтора не повод молчать о застрявшей
                # операции.
                new_rows.append(r)
        if not new_rows:
            continue
        lines = ["⚠️ <b>Застрявшие операции</b>\n"]
        for r in new_rows[:10]:
            if r["postponed"]:
                icon = "🔁"
            elif r["status"] == "pending":
                icon = "🕐"
            else:
                icon = "⏳"
            lines.append(
                f"{icon} #{r['id']} <code>{r['op_type']}</code> — "
                f"{op_status.label(r['status'])}, {int(r['age_min'])} мин "
                f"(владелец {r['owner_id']})"
            )
            # Причина — только у откладываемых: без неё «застряла» читается
            # как повод отменить и запустить заново, а повторный запуск по
            # флуд-паузе только добирает ограничений.
            if r["postponed"] and r["reason"]:
                lines.append(f"    <i>{str(r['reason'])[:150]}</i>")
        lines.append(
            "\n<i>«ожидает» не разбирается → проверьте воркер и тип операции; "
            f"«выполняется» зависло → будет авто-сброшено (не более "
            f"{_MAX_REVIVES} раз, дальше операция помечается ошибкой); "
            f"🔁 — срок переносим мы больше {_POSTPONED_TOO_LONG_H} ч, "
            f"работа не идёт.</i>")
        try:
            await bot.send_message(aid, "\n".join(lines), parse_mode="HTML")
        except Exception:
            log_exc_swallow(log, f"op_worker alert send to {aid} failed")
            # Отметки заняты ДО отправки (иначе два круга подряд объявили бы
            # одно и то же), поэтому у неудачной доставки нужен путь назад:
            # иначе алерт о застрявших операциях пропадал на всё окно, а
            # докстринг окна обещает ровно обратное — «потерянный алерт
            # вернётся, пока операция ещё застрявшая».
            for r in new_rows:
                await db.notify_dedup_forget(
                    pool, aid, f"op-stuck-alert:{int(r['id'])}")


# Защитные записи, сбой которых владелец обязан УВИДЕТЬ. Значение — что именно
# перестало защищать, его словами.
#
# ПОЧЕМУ ЭТО НУЖНО. У каждой такой записи есть повторная попытка, log.error и
# счётчик (цикл «молчаливый сбой защитной записи»). Но логи владелец не читает,
# а счётчики живут в памяти процесса и отдаются только на /metrics — сборщика
# метрик в проде нет, и при рестарте они обнуляются. То есть сбой защиты
# по-прежнему происходил МОЛЧА: следующая попытка делала реальное действие
# второй раз (повторные приглашения, второй пост, второе сообщение человеку),
# а узнать об этом было негде.
_PROTECTIVE_FAILURE_COUNTERS = {
    # Не сырой `..._pacing_sync_errors_total`: одиночный сбой обмена ничего не
    # теряет (накопленное уходит следующим кругом через 5 с), а тревога на
    # каждый блип базы приучала владельца её не читать. Тревога — только когда
    # обмен стоит дольше минуты подряд.
    "infragram_pacing_sync_stalled_total":
        "обмен темпом флота с базой стоит дольше минуты: соседние процессы не "
        "видят флудов этого, а если процесс перезапустится раньше, чем база "
        "ответит, выученная осторожность аккаунтов потеряется — проверьте "
        "доступность базы",
    "infragram_requeue_write_failures_total":
        "повтор операции — не записался, и операцию, которую ошибка только "
        "отложила, автомат не поднял: её придётся запустить заново вручную",
    "infragram_op_close_write_failures_total":
        "исход операции — не сохранился: операция отработала, но в списке "
        "осталась «работает», и её поднимет сторож зависших (повтор пропустит "
        "уже сделанное)",
    "infragram_executor_standdown_tasks_left_total":
        "при передаче очереди другому процессу операции не остановились в "
        "срок, а аренды их аккаунтов уже сняты: тот же аккаунт может "
        "оказаться в работе у двух процессов сразу (AUTH_KEY_DUPLICATED) — "
        "проверьте аккаунты операций из лога",
    "infragram_unplanned_write_cancel_failures_total":
        "защитная запись потеряна не на плановом выпуске, а при передаче "
        "очереди другому процессу или снятии зависшего прогона: повторный "
        "прогон может сделать те же цели второй раз (повторные приглашения, "
        "второй пост, второе сообщение человеку)",
    "infragram_shield_apply_write_failures_total":
        "Account Shield признал аккаунт опасным, но не смог его остановить "
        "(запись охлаждения или паузы не прошла): аккаунт остаётся активным и "
        "может уйти в следующую массовую операцию — отключите его вручную",
    "infragram_maintenance_step_failures_total":
        "сторож воркера падает: сброс зависших операций, уборка занятых "
        "аккаунтов или оповещения могли не сработать",
    "infragram_broadcast_stop_write_failures_total":
        "остановка рассылки — не записалась в базу: после перезапуска "
        "процесса остановленная рассылка может продолжить уходить людям",
    "infragram_invite_dedup_write_failures_total":
        "дедуп инвайта — возможны повторные приглашения тем же людям",
    "infragram_invite_unmark_failures_total":
        "предзапись инвайта не снята — цели числятся приглашёнными, хотя "
        "Telegram их не рассматривал, и больше не позовутся",
    "infragram_broadcast_pin_write_failures_total":
        "id рассылки не закрепился за операцией — рассылка не запущена и "
        "снята; без этого отказа повтор операции отправил бы сообщение всей "
        "аудитории второй раз",
    "infragram_network_node_mark_write_failures_total":
        "отметка созданного узла связки — не записалась: объект создан, но план "
        "о нём не знает, и следующий прогон развёртывания создал бы второй "
        "такой же канал",
    "infragram_gp_asset_mark_write_failures_total":
        "id созданного канала или бота (Global Presence) — не записался в "
        "цель: цель закрыта на месте, иначе разбор брошенных целей счёл бы "
        "её незапущенной и аккаунт создал бы второй такой же ресурс",
    "infragram_network_broadcast_mark_write_failures_total":
        "отметка о запуске рассылки по боту (сетевая рассылка) — не записалась "
        "в базу: рассылка по этому боту не запущена, иначе повторный прогон "
        "операции отправил бы сообщение всей его аудитории второй раз",
    "infragram_broadcast_subset_write_failures_total":
        "список получателей рассылки не сохранился — рассылка не запущена и "
        "снята; без этого отказа докатка после перезапуска отправила бы её "
        "всей аудитории бота",
    "infragram_broadcast_dedup_read_failures_total":
        "список уже доставленных у рассылки не прочитался — рассылка отложена; "
        "без этого отказа вся аудитория получила бы сообщение второй раз",
    "infragram_dm_dedup_write_failures_total":
        "дедуп ЛС — сообщение не отправлено, потому что метка не записалась; "
        "без неё следующий прогон написал бы человеку второй раз",
    "infragram_dm_unmark_failures_total":
        "предзапись ЛС не снята — человек числится получившим сообщение, "
        "хотя Telegram его не рассматривал, и больше ему не напишут",
    "infragram_dm_settle_write_failures_total":
        "исход ЛС не записался — на экранах кампании отправка, которой не "
        "было (или наоборот), и счёт по статусам врёт",
    "infragram_anti_storm_arm_write_failures_total":
        "защита от волны банов не включилась: замедление флота не записалось, и аккаунты продолжают работать в полном темпе ровно тогда, когда Telegram их чистит — остановите массовые операции вручную",
    "infragram_anomaly_check_failures_total":
        "разбор аномалий ослеп: часть проверок здоровья продукта не работает, и «всё в порядке» на экране может значить «посмотреть не смогли» (метка detector говорит, какая именно)",
    "infragram_queue_frozen_check_failures_total":
        "детектор «очередь не разбирается» ослеп: если исполнитель операций "
        "встанет, никто об этом не скажет — на экране остановка выглядит "
        "обычным «ожидает»",
    "infragram_journal_write_failures_total":
        "строка успеха в журнале — повтор операции сделает действие второй раз",
    "infragram_account_cooldown_write_failures_total":
        "пауза аккаунта — флуд-пауза могла не лечь, это риск бана",
    "infragram_account_rest_write_failures_total":
        "отдых аккаунта после тяжёлого прогона — после рестарта аккаунт "
        "выглядит отдохнувшим и может уйти во второй удар сразу",
    "infragram_invite_dedup_read_failures_total":
        "журнал приглашений — не прочитался, и на том прогоне операция могла "
        "позвать людей, которых уже приглашала: это главный риск бана",
    "infragram_opt_out_read_failures_total":
        "реестр «не писать» — не прочитался, и сообщение могло уйти тем, кто "
        "прямо просил больше им не писать",
    "infragram_daily_limit_read_failures_total":
        "суточный лимит аккаунта — счёт сделанного за сутки не прочитался, и "
        "на том прогоне лимит не действовал: аккаунт мог сделать дневную норму "
        "второй раз",
    "infragram_journal_read_failures_total":
        "журнал сделанного — не прочитался, и операция отложена на повтор: "
        "так она не повторит то, что уже сделала",
    "infragram_budget_write_failures_total":
        "суточный счёт действий аккаунта — лимит недосчитает сделанное, и "
        "следующая операция может взять аккаунт сверх него",
    "infragram_strike_history_write_failures_total":
        "история удара — не записалась: интервал повтора эту цель не увидит, и "
        "следующий заход по ней пойдёт как первый",
    "infragram_restriction_write_failures_total":
        "найденное ограничение аккаунта — не записалось: аккаунт не уйдёт в "
        "карантин и попадёт в следующую операцию, а волна банов его не посчитает",
    "infragram_notifications_undelivered_total":
        "отчёт об операции не доехал до владельца",
    "infragram_notifications_bad_content_total":
        "отчёт об операции не приняли из-за самого текста (битый HTML или длина) "
        "— аварийная отправка простым текстом тоже не прошла; операция выполнена, "
        "её итог записан, чинить надо формат отчёта",
    "infragram_recurring_reschedule_failures_total":
        "следующий запуск повторяющейся операции не поставлен — она остановилась",
    # Не сырой `..._lease_errors_total`: на сбое запроса правило «очередь
    # разбирает один процесс» НЕ нарушается — держатель работает только в
    # пределах срока аренды, а процесс без аренды очередь не берёт
    # (replica_guard.acquire_executor_lease). Тревога — когда держатель не смог
    # продлить аренду дольше срока и очередь встала.
    "infragram_executor_lease_lost_total":
        "аренда исполнителя — база не отвечала дольше срока аренды, и процесс "
        "отпустил очередь, чтобы не стать вторым исполнителем: операции стояли, "
        "пока база не ответила",
    "infragram_growth_dedup_read_failures_total":
        "список уже отработанных групп Growth Agent — не прочитался, и операция "
        "отложена на повтор: так промо не уйдёт в те же группы второй раз",
    "infragram_growth_dedup_write_failures_total":
        "группа Growth Agent — не записалась в отработанные, и поста в неё не "
        "было: иначе следующий запуск отправил бы туда промо второй раз",
}

# Повтор про ОДИН вид сбоя одному админу — не чаще этого окна (переживает
# рестарт, как и окно алертов о застрявших операциях).
_PROTECTIVE_ALERT_REPEAT_S = 3 * 3600

# Сколько даём последнему сливу защитных тревог на остановке. Коротко
# намеренно: уборка уже сделана, а платформа убивает контейнер по своему
# таймауту, и зависший слив забрал бы остаток уборки (закрытие пула и сессии).
_SHUTDOWN_ALERT_FLUSH_S = 5.0

# Сколько даём уже ОТМЕНЁННЫМ задачам операций свернуться на остановке.
# Отдельно от `grace_s`: там ждут, пока операция доработает сама, здесь — пока
# отменённая задача добежит до своего `finally` и запишет отметки, пока пул
# ещё открыт. Коротко: это одна-две записи в базу, а платформа убивает
# контейнер по своему таймауту.
_SHUTDOWN_CANCEL_GRACE_S = 2.0


# Счётчики из списка выше, которые НЕ про запись в базу: здесь сбой —
# доставка сообщения через Telegram. Общая приписка «запись не легла в базу,
# скорее всего Postgres» под ними вводила в заблуждение: владелец шёл
# проверять базу, хотя с ней всё было в порядке, а операция уже выполнена
# и её итог записан.
_DELIVERY_FAILURE_COUNTERS = frozenset({
    "infragram_notifications_undelivered_total",
    "infragram_notifications_bad_content_total",
})

# Счётчики из списка выше, которые про ДОСТУПНОСТЬ базы, а не про запись,
# мешающую сделать действие второй раз. Под приписку «повтор может сделать
# реальное действие дважды» они не подходят: на этих сбоях действия не
# удваиваются (аренда держит одного исполнителя, темп копится в памяти до
# ответа базы), и такая приписка гнала владельца проверять повторы, которых
# не было.
_AVAILABILITY_FAILURE_COUNTERS = frozenset({
    "infragram_pacing_sync_stalled_total",
    "infragram_executor_lease_lost_total",
})


_MAINTENANCE_FAILURE_COUNTERS = frozenset({
    "infragram_maintenance_step_failures_total",
})


def _protective_alert_text(fresh: list) -> str:
    """Текст тревоги о сбое защиты. ЧИСТАЯ: на входе (name, what, delta).

    Сбой шага обслуживания сам по себе не подтверждает сбой записи,
    недоступность базы или потерю защиты от повторного выполнения.
    """
    delivery_items = [f for f in fresh if f[0] in _DELIVERY_FAILURE_COUNTERS]
    avail_items = [f for f in fresh if f[0] in _AVAILABILITY_FAILURE_COUNTERS]
    maintenance_items = [f for f in fresh if f[0] in _MAINTENANCE_FAILURE_COUNTERS]
    db_items = [f for f in fresh if f[0] not in _DELIVERY_FAILURE_COUNTERS
                and f[0] not in _AVAILABILITY_FAILURE_COUNTERS
                and f[0] not in _MAINTENANCE_FAILURE_COUNTERS]
    if db_items:
        title = "⚠️ <b>Защита не записалась</b>\n"
    elif avail_items:
        title = "⚠️ <b>База не отвечала</b>\n"
    elif maintenance_items:
        title = "⚠️ <b>Сбой обслуживания воркера</b>\n"
    else:
        title = "⚠️ <b>Сообщение не доставлено</b>\n"
    lines = [title]
    for _name, what, delta in db_items + avail_items + maintenance_items + delivery_items:
        lines.append(f"• {what} — {int(delta)} {plural(int(delta), 'раз', 'раза', 'раз')}")
    if db_items:
        lines.append(
            "\n<i>Запись, которая не даёт сделать действие второй раз, не легла "
            "в базу (скорее всего, Postgres был недоступен). Повтор таких "
            "операций может сделать реальное действие дважды — проверьте базу, "
            "прежде чем повторять.</i>")
    if avail_items:
        lines.append(
            "\n<i>Postgres долго не отвечал. Действия из-за этого не "
            "удваиваются: очередь разбирал не больше чем один процесс, а темп "
            "флота ждал базу в памяти. Проверьте доступность базы.</i>")
    if maintenance_items:
        lines.append(
            "\n<i>Сам по себе сбой обслуживания не подтверждает потерю записи "
            "или сбой базы. Проверьте журнал воркера и итог операций с неизвестным "
            "результатом, прежде чем их повторять.</i>")
    if delivery_items:
        lines.append(
            "\n<i>Telegram не принял сообщение с отчётом и после повторных "
            "попыток — очередь доставки повторяла его до суток (сеть, "
            "перегрузка или лимит Telegram). Сама операция при этом "
            "выполнена и её итог записан — повторять её не нужно, результат "
            "виден в карточке операции.</i>")
    return "\n".join(lines)


def _counter_total(counters: dict, name: str) -> float:
    """Сумма счётчика по всем меткам: в срезе имена идут как name{label="..."}."""
    return float(sum(
        v for k, v in counters.items()
        if k == name or k.startswith(name + "{")))


# За сколько дней до истечения последней живой сессии админки предупредить,
# что защитные тревоги станут немыми. Неделя — чтобы хватило и на отпуск.
_ALERT_CHANNEL_WARN_DAYS = 7
# Новость одна и та же, а сторож ходит раз в час: не чаще раза в сутки.
_ALERT_CHANNEL_REPEAT_S = 24 * 3600


async def _watchdog_alert_channel_expiry(pool: asyncpg.Pool, bot) -> None:
    """Предупредить о скорой немоте защитных тревог, пока это ещё можно доставить.

    ПОЧЕМУ ЭТО ВООБЩЕ НУЖНО. Весь слой защитных отказов кончается одним
    получателем: `platform_alert_recipients` = `ADMIN_IDS` ∪ живые сессии
    админки. В обычной установке `ADMIN_IDS` не задан (так и написано в
    докстринге этой двери), то есть единственный получатель — сессия админки.
    А она живёт `ADMIN_SESSION_TTL_HOURS` (по умолчанию 30 дней) с последнего
    входа секретной фразой и истекает САМА.

    В день истечения немыми становятся сразу все защитные тревоги: сбой
    предзаписи дедупа инвайта, не поставленная пауза опасного аккаунта,
    отменённая защитная запись. Счётчик
    `infragram_protective_alerts_no_recipient_total` это зафиксирует, но
    прочитать его будет некому — ровно потому, что читателя не осталось.

    Значит сказать об этом можно только ЗАРАНЕЕ, пока доступ ещё жив и
    сообщение ещё доставляется. Это и есть единственное окно, и сторож смотрит
    в него: постоянного получателя нет, последняя сессия истекает на днях —
    один раз в сутки говорим об этом и даём оба выхода.

    Молчит, когда предупреждать не о чем: есть постоянный получатель (канал не
    истекает), до истечения ещё далеко, или получателей уже нет вовсе — это
    случай счётчика выше, а не этого сторожа.
    """
    if bot is None:
        return
    try:
        from bot.utils.subscription import (
            permanent_alert_recipients,
            platform_alert_recipients,
        )

        # Получателей берём ТОЛЬКО у общей двери — узкий список не включает
        # вошедших в админку по секрету (храповик
        # tests/test_a_protective_alert_reaches_someone.py).
        recipients = set(await platform_alert_recipients(pool) or ())
        # А «кто из них не истекает» — у своей двери. Соблазн вычесть
        # сессионных из всех получателей обманчив: у аккуратного владельца id
        # в ADMIN_IDS и вход в админку — один и тот же человек, разница
        # множеств пуста, и сторож решил бы, что постоянного получателя нет.
        # Владелец получал бы предупреждение о немоте канала, который не
        # замолкает вообще, а ложная тревога здесь дороже молчания.
        permanent = set(permanent_alert_recipients() or ())
    except Exception as e:
        log_exc_swallow(log, f"op_worker: получатели защитных тревог не прочитались: {e}")
        return
    if not recipients:
        # Сообщать уже некому: об этом говорит
        # infragram_protective_alerts_no_recipient_total, а не этот сторож.
        return
    if permanent:
        # Есть получатель, который не истекает — канал надёжен.
        return
    row = await _safe_fetchrow(
        pool,
        "SELECT MAX(expires_at) AS last FROM platform_admin_sessions "
        "WHERE expires_at > now()",
        log_ctx="[alert_channel_expiry]")
    last = row["last"] if row is not None else None
    if last is None:
        return
    import datetime as _dt_ace

    try:
        left_s = (last - _dt_ace.datetime.now(last.tzinfo)).total_seconds()
    except Exception as e:
        log_exc_swallow(log, f"op_worker: срок сессии админки не разобрался: {e}")
        return
    if left_s > _ALERT_CHANNEL_WARN_DAYS * 86400:
        return
    _days = int(left_s // 86400)
    _when = f"через {_days} дн." if _days >= 1 else "менее чем через сутки"
    text = (
        "⚠️ <b>Защитные тревоги скоро станут немыми</b>\n\n"
        f"Доступ в админку истекает {_when}, и других получателей нет: "
        "<code>ADMIN_IDS</code> не задан. После истечения сообщения о сбоях "
        "защиты — незаписанный дедуп инвайта, не поставленная пауза опасного "
        "аккаунта и остальные — уйдут в пустоту, и узнать о них будет негде."
        "\n\nЧто сделать, любое из двух:\n"
        "• снова войти в админку секретной фразой — доступ продлится;\n"
        "• задать <code>ADMIN_IDS</code> своим Telegram-id в переменных "
        "окружения — тогда тревоги будут уходить всегда, независимо от входов."
    )
    for aid in sorted(int(a) for a in recipients):
        try:
            if not await db.notify_dedup_ok(
                    pool, int(aid), "alert-channel-expiry", _ALERT_CHANNEL_REPEAT_S):
                continue
        except Exception:
            # Fail-open: сбой анти-повтора не повод молчать о скорой немоте.
            pass
        try:
            await bot.send_message(int(aid), text, parse_mode="HTML")
            _reliability_metric("infragram_alert_channel_expiry_warnings_total")
        except Exception:
            log_exc_swallow(
                log, f"op_worker: предупреждение о немоте тревог не ушло {aid}")
            # Окно анти-повтора уже занято — вернуть, иначе следующая попытка
            # будет только через сутки.
            try:
                await db.notify_dedup_forget(pool, int(aid), "alert-channel-expiry")
            except Exception:
                pass


async def _watchdog_protective_failures(
    pool: asyncpg.Pool, bot: Bot, seen: dict,
) -> None:
    """Сбой защитной записи уходит админу словами, а не только в лог.

    `seen` — база отсчёта, живёт в `run` (не в модуле): счётчики метрик тоже
    живут в памяти процесса, так что переживать рестарт тут нечему.

    Порядок важен: база отсчёта двигается ТОЛЬКО после успешной отправки.
    Иначе пустой список админов или сбой доставки теряли бы сообщение навсегда
    — ровно та ошибка, которую уже разбирали на алертах о застрявших операциях.
    """
    try:
        from services import metrics as _m

        counters = (_m.snapshot() or {}).get("counters") or {}
    except Exception as e:
        log_exc_swallow(log, f"op_worker protective snapshot error: {e}")
        return

    grown = []
    for name, what in _PROTECTIVE_FAILURE_COUNTERS.items():
        total = _counter_total(counters, name)
        delta = total - float(seen.get(name) or 0.0)
        if delta > 0:
            grown.append((name, what, delta, total))
    if not grown:
        return

    log.error("op_worker: защитные записи не легли: %s",
              [(n, int(d)) for n, _w, d, _t in grown])

    try:
        from bot.utils.subscription import platform_alert_recipients

        admin_ids = await platform_alert_recipients(pool)
    except Exception:
        log.debug("platform_alert_recipients fallback: returning empty set")
        admin_ids = set()
    if not admin_ids:
        # Никому не ушло — база отсчёта не двигается, сообщение вернётся. Но
        # «вернётся» здесь означает «не доедет никогда»: получателя нет, и
        # следующий круг пройдёт так же. Поэтому сам факт недоставки — счётчик,
        # а не только строка в логе: иначе полный отказ оповещений о защите
        # виден лишь тому, кто читает лог воркера.
        log.critical(
            "op_worker: о сбое защитных записей сообщить НЕКОМУ (ADMIN_IDS "
            "пуст) — %s", [n for n, _w, _d, _t in grown],
        )
        _reliability_metric("infragram_protective_alerts_no_recipient_total",
                            where="watchdog")
        return

    delivered: set = set()
    for aid in admin_ids:
        fresh = []
        for name, what, delta, total in grown:
            try:
                if await db.notify_dedup_ok(
                        pool, int(aid), f"protective:{name}",
                        _PROTECTIVE_ALERT_REPEAT_S):
                    fresh.append((name, what, delta))
            except Exception:
                # Fail-open: сбой анти-спама не повод молчать о сбое защиты.
                fresh.append((name, what, delta))
        if not fresh:
            continue
        lines = [_protective_alert_text(fresh)]
        try:
            await bot.send_message(aid, "\n".join(lines), parse_mode="HTML")
            delivered.update(n for n, _w, _d in fresh)
        except Exception:
            log_exc_swallow(log, f"op_worker protective alert send to {aid} failed")
            # База отсчёта и так не двинется (см. ниже), но окно анти-повтора
            # уже занято — без возврата сообщение о сбое защиты пришло бы на
            # три часа позже, чем нужно. Тот же возврат, что у итога операции.
            for _n, _w, _d in fresh:
                await db.notify_dedup_forget(pool, int(aid), f"protective:{_n}")

    for name, _what, _delta, total in grown:
        if name in delivered:
            seen[name] = total


async def _nap_with_pickup(pool: asyncpg.Pool, bot: Bot, seconds: float,
                           role: str, claims: "asyncio.Lock | None" = None) -> None:
    """Сон поллера между кругами, который прерывает новая операция.

    Раньше здесь был голый `asyncio.sleep(_POLL_INTERVAL)`, и операция,
    поставленная владельцем, ждала его целиком: от «Запустить» до старта в
    среднем ~4 с, до 10 с (services/op_submit_wake.py). Теперь `submit` будит
    сон, и делается ТОТ ЖЕ разбор очереди, что на круге, — без сторожей и
    обслуживания, чтобы их ритм по счётчику кругов не менялся. Потом сон
    продолжается до конца интервала.

    Разбор только под арендой исполнителя (её проверяет и диспетчер подсказок
    фабрики): будильник не даёт права брать очередь. `claims` — замок, которым
    круг уже сериализует захваты подсказок; разбор по будильнику встаёт в ту
    же очередь, а не идёт параллельно с ними.
    """
    from services import op_submit_wake as _wake

    deadline = time.monotonic() + max(0.0, seconds)
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return
        if not await _wake.nap(left):
            return
        if _shutting_down:
            return
        try:
            if claims is None:
                if await _rguard.acquire_executor_lease(pool, _WORKER_ID, role):
                    await _process_pending(pool, bot)
            else:
                async with claims:
                    if await _rguard.acquire_executor_lease(pool, _WORKER_ID, role):
                        await _process_pending(pool, bot)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("op_worker: разбор очереди по будильнику упал: %s", e)


async def run(pool: asyncpg.Pool, bot: Bot) -> None:
    """Запускается как asyncio.create_task(op_worker.run(pool, bot)) в main.py.

    ОЧЕРЕДЬ РАЗБИРАЕТ ОДИН ПРОЦЕСС, и это держится арендой исполнителя
    (`replica_guard.acquire_executor_lease`), а не договорённостью. Почему так:
    исходно лимиты флуда, потолки параллельности на владельца и троттлы
    восстановления жили в ПАМЯТИ процесса, и две реплики с ролью worker
    разгоняли темп по флоту вдвое. С 01.11.2026 темп флота и осторожность
    аккаунтов общие (Postgres, `services/pacing_store.py`), потолок на
    владельца держит SQL поллера, но в памяти ещё остаются троттлы
    восстановления и др. (`KNOWN_DIVERGENCE`), а сторожа ниже не отличают
    свои операции от чужих.

    Второй процесс при этом живёт и отдаёт мини-апп и бота — он лишь не берёт
    операции и не водит сторожей. Сторожа без аренды особенно опасны:
    `_reset_stale_running` и `_watchdog_stale` возвращают в очередь всё, что
    висит в 'running', то есть ЖИВЫЕ операции чужого процесса — тот бы пошёл
    выполнять их второй раз, а бюджет живучести списался бы впустую.

    Сбой самого запроса аренды — fail-open: разбираем очередь, как раньше. Без
    БД процесс всё равно ничего не сделает, а остановка исполнителя из-за
    сетевого блипа останавливает ВСЕ операции продукта.
    """
    log.info("Operation worker started (parallel mode, max=%d)", _MAX_PARALLEL)
    # ПОЧЕМУ ЭТО КРИЧИТ НА СТАРТЕ. Защитные счётчики (дедуп инвайта, журнал
    # сделанного, пауза аккаунта, предзаписи) доходят до человека ровно одним
    # путём: сообщением админам из ADMIN_IDS. Переменная пустая — сторож
    # защитных сбоев молча возвращается КАЖДЫЙ круг, и о том, что защита от
    # повторного реального действия перестала писаться, не узнаёт никто. Это
    # тот самый класс «механизм исправен и при этом не выполняется ни разу»:
    # счётчики растут, отчёты пишутся, адресата нет.
    try:
        from bot.utils.subscription import _admin_ids as _aids_check

        if not _aids_check():
            log.critical(
                "ADMIN_IDS пуст: оповещения о сбое защитных записей (дедуп "
                "инвайта, журнал сделанного, пауза аккаунта) отправлять НЕКОМУ "
                "— они останутся только в логах, которых никто не читает. "
                "Укажите ADMIN_IDS в переменных окружения."
            )
            _reliability_metric("infragram_protective_alerts_no_recipient_total",
                                where="startup")
    except Exception:
        log_exc_swallow(log, "op_worker: проверка получателя защитных алертов")
    _role = (os.getenv("INFRAGRAM_ROLE") or "all").strip().lower()
    from services import poller_pulse as _poller_pulse
    from services.factory_dispatch_hint import listen
    from services.owner_health_hint import listen as listen_owner_health

    factory_wake = listen(pool, immediate=_role == "all" and not sharded_mode())
    await _ensure_claimed_by_column(pool)
    # Хартбит ДО первого отбора: при горизонтальном исполнителе лидер судит о
    # живости хозяина операции по нему, и операция, взятая процессом без
    # хартбита, выглядела бы брошенной.
    await _rguard.beat(pool, _WORKER_ID, _role)
    await _maintenance_step("private_factory_lease_restore", factory_wake.restore_waits)
    cancel_orphan_scan = _CancelOrphanScan()
    _did_startup_reset = False
    _lease_denied_log_at = 0.0
    # База отсчёта для счётчиков защитных записей — локальная, не модульная.
    _protective_seen: dict = {}
    _watchdog_tick = 0
    health_recovery = None
    while True:
        # Счётчик двигается ДО работы: иначе сбой в разборе очереди заодно
        # останавливал бы и сторожей, которые в этот момент нужнее всего.
        _watchdog_tick += 1
        # Готовность процесса-исполнителя (/health/ready в роли worker)
        # смотрит на этот пульс: круг идёт и без аренды — процесс ждёт её.
        _poller_pulse.beat()
        if not await _rguard.acquire_executor_lease(pool, _WORKER_ID, _role):
            if sharded_mode():
                # ГОРИЗОНТАЛЬНЫЙ ИСПОЛНИТЕЛЬ: без лидерства операции всё равно
                # разбираем — у каждой есть хозяин (claimed_by), и сторожа
                # лидера живые операции этого процесса не трогают. Сторожей
                # очереди и уборку на старте ведёт лидер; здесь только свои.
                await _maintenance_step("private_factory_lease_handoff", factory_wake.advance_ready_waits)
                await _follower_round(pool, bot, _watchdog_tick, _protective_seen)
                await asyncio.sleep(_POLL_INTERVAL)
                continue
            _reliability_metric("infragram_executor_lease_denied_total")
            _now = time.monotonic()
            if _now - _lease_denied_log_at > 60:
                _lease_denied_log_at = _now
                log.warning(
                    "op_worker: очередь разбирает другой процесс (аренда "
                    "исполнителя у %s), этот ждёт и операций не берёт. Так "
                    "сторожа не снимают чужие живые операции; если держатель "
                    "умрёт, аренда освободится сама.",
                    await _rguard.executor_lease_holder(pool) or "неизвестно")
            # Пропустить круг недостаточно: операции, запущенные здесь до
            # потери аренды, идут своими задачами и про аренду не знают, а
            # новый держатель уже перезапускает их как жертв падения.
            await _stand_down_after_lease_loss(pool)
            await asyncio.sleep(_POLL_INTERVAL)
            continue
        if not _did_startup_reset:
            # Уборка после падения — только у держателя аренды и только один
            # раз за жизнь процесса. Флаг ставится ПОСЛЕ успешного прохода:
            # если уборка упала, исключение уводит `run`, присмотр зовёт её
            # заново, и уборка повторится — как было до аренды.
            await _reset_stale_running(pool, bot)
            _did_startup_reset = True
        await _maintenance_step("private_factory_lease_handoff", factory_wake.advance_ready_waits)
        if health_recovery is not None:
            if await _restore_unconfirmed_health_claim(pool, health_recovery):
                health_recovery = None
        try:
            await _process_pending(pool, bot)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("op_worker error: %s", e)
        # ОБСЛУЖИВАНИЕ ЦИКЛА ТОЖЕ ПОД ЗАЩИТОЙ. Раньше эти четыре вызова стояли
        # ЗА try, и любое исключение из них не костило один круг, а завершало
        # `run`. Присмотр (service_supervisor) звал `run` заново, а её первое
        # действие — `_reset_stale_running`, который возвращает в очередь ВСЁ, что
        # висит в 'running', списывая каждой операции единицу бюджета живучести.
        # Задачи операций при этом живут своей жизнью (create_task), то есть
        # перезапуск цикла бил по работе, которая идёт прямо сейчас: прогресс
        # обнулялся, операция показывалась владельцу как «ожидает», а через
        # _MAX_REVIVES таких перезапусков здоровая многочасовая рассылка
        # объявлялась ядовитой и падала в 'failed'. Ровно тот класс, который
        # разбирает докстринг `shutdown`: бюджет живучести тратится только на
        # операции, которые РОНЯЮТ воркер, а не на наши собственные рестарты.
        try:
            # Heartbeat аренды: пока процесс жив, его аккаунты не уводит другая
            # реплика. Каждые ~30с — на порядок чаще TTL (15 мин), так что одна
            # неудачная попытка ничего не роняет.
            # КАЖДЫЙ шаг в своей защите: раньше все шесть стояли в одном try,
            # и исключение в раннем стороже забирало весь остаток круга — в
            # том числе последний, которым владелец узнаёт о сбое защитных
            # записей. См. _maintenance_step.
            if sharded_mode():
                # Свои операции, которые уже числятся за другим процессом, —
                # погасить (см. _fence_lost_ops).
                await _maintenance_step(
                    "fence_lost_ops", lambda: _fence_lost_ops(pool))
            # Кнопки владельца, которые обязаны ОСТАНОВИТЬ идущий проход, а не
            # ждать его конца: пауза, снятие аккаунта, отмена, на которую
            # исполнитель не ответил. Каждый круг — это и есть скорость реакции
            # на кнопку (см. _enforce_owner_stops).
            await _maintenance_step(
                "enforce_owner_stops", lambda: _enforce_owner_stops(pool))
            if _watchdog_tick % 3 == 0:
                await _maintenance_step("renew_leases", renew_leases)
                # Признак жизни самого поллера: единственный способ узнать
                # снаружи, что очередь ещё кто-то разбирает
                # (operation_bus.queue_frozen).
                await _maintenance_step(
                    "poller_alive",
                    lambda: _obus_reg.mark_poller_alive(pool, _WORKER_ID))
            # Run stale-running watchdog every 6 poll cycles (~1 minute)
            if _watchdog_tick % 6 == 0:
                await _maintenance_step(
                    "watchdog_stale", lambda: _watchdog_stale(pool, bot))
                if sharded_mode():
                    # Операции умерших исполнителей — сразу, а не через час.
                    await _maintenance_step(
                        "sweep_dead_executor_ops",
                        lambda: _sweep_dead_executor_ops(pool, bot))
                # Сразу после сброса зависших op снимаем их залипшие in_operation-флаги
                # (аккаунты-«зомби» иначе молча выпадают из warmup/ghost/rotation).
                await _maintenance_step(
                    "reconcile_in_operation", lambda: _reconcile_in_operation(pool))
                # Там же — отмены, закрыть которые было некому: сторож выше
                # лечит только 'running', а отменённая на ходу операция
                # терминальна и не чинится ни рестартом, ни временем.
                await _maintenance_step(
                    "watchdog_cancelled_orphans",
                    lambda: _watchdog_cancelled_orphans(pool, bot, scan=cancel_orphan_scan))
            if _watchdog_tick % 3 == 0:
                async def advance_geo_series():
                    from services.geo_channel_series import advance_due

                    await asyncio.wait_for(advance_due(pool), timeout=3)

                await _maintenance_step("geo_channel_series", advance_geo_series)
            # Alert admins about stuck operations every ~5 minutes (30 cycles)
            if _watchdog_tick % 30 == 0:
                await _maintenance_step(
                    "watchdog_alerts", lambda: _watchdog_alerts(pool, bot))
            # Раз в ~час: предупредить, пока предупреждать ещё есть кому, что
            # получатель защитных тревог скоро истечёт (см. докстринг сторожа).
            if _watchdog_tick % 360 == 0:
                await _maintenance_step(
                    "watchdog_alert_channel",
                    lambda: _watchdog_alert_channel_expiry(pool, bot))
                # Там же — расписания, оборвавшиеся на закрытии круга: круг
                # закрыт, следующий не поставлен, и закрытую операцию больше
                # никто не смотрит. Без этого автопостинг умирал от одного
                # неудачно совпавшего деплоя — молча и навсегда.
                await _maintenance_step(
                    "watchdog_recurring_chain",
                    lambda: _watchdog_recurring_chain(pool, bot))
                # Там же — сбой защитных записей: он опаснее застрявшей
                # операции (повторное РЕАЛЬНОЕ действие), а виден был только
                # в логах и во внутреннем счётчике.
                await _maintenance_step(
                    "watchdog_protective_failures",
                    lambda: _watchdog_protective_failures(
                        pool, bot, _protective_seen))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("op_worker watchdog cycle error: %s", e)
        if not factory_wake.immediate:
            await _nap_with_pickup(pool, bot, _POLL_INTERVAL, _role)
            continue
        # Wait independently, serialize claims (both read the same in-process
        # capacity), and retain the ordinary scan deadline if nothing wakes us.
        deadline = time.monotonic() + _POLL_INTERVAL
        claims = asyncio.Lock()

        async def dispatch_submit_wake():
            # Новая операция владельца — сразу, а не через остаток интервала
            # (см. _nap_with_pickup). Тот же замок, что у подсказок ниже.
            await _nap_with_pickup(
                pool, bot, deadline - time.monotonic(), _role, claims)

        async def dispatch_factory_hint():
            hints = await factory_wake.take(_POLL_INTERVAL)
            if hints:
                async with claims:
                    if await _rguard.acquire_executor_lease(pool, _WORKER_ID, _role):
                        await _process_pending(pool, bot, factory_hint_ids=hints)

        if _role == "all" and not sharded_mode() and health_recovery is None:
            with listen_owner_health(pool) as health_wake:
                async def dispatch_owner_health_hint():
                    nonlocal health_recovery
                    if health_wake is None:
                        return
                    hints = await health_wake.take(_POLL_INTERVAL)
                    if hints:
                        async with claims:
                            if deadline - time.monotonic() >= 0.8:
                                # The claim verifies the existing lease in SQL.
                                # A hint never renews or takes over leadership.
                                health_recovery = await _process_pending(
                                    pool, bot, health_hint_ids=hints)

                await asyncio.gather(
                    _maintenance_step("factory_dispatch_hint", dispatch_factory_hint),
                    _maintenance_step("owner_health_dispatch_hint", dispatch_owner_health_hint),
                    _maintenance_step("submit_wake", dispatch_submit_wake),
                )
        else:
            await asyncio.gather(
                _maintenance_step("factory_dispatch_hint", dispatch_factory_hint),
                _maintenance_step("submit_wake", dispatch_submit_wake),
            )
        await _nap_with_pickup(pool, bot, deadline - time.monotonic(), _role, claims)


async def _follower_round(
    pool: asyncpg.Pool, bot: Bot, tick: int, protective_seen: dict,
) -> None:
    """Один круг исполнителя без лидерства (OP_SHARDED_EXECUTOR=1).

    Разбирает очередь и обслуживает ТОЛЬКО своё: гасит операции, которые уже
    числятся за другим процессом, продлевает свои аренды, отмечает живость
    поллера, чинит свои сироты и доносит свои защитные счётчики (они живут в
    памяти каждого процесса). Сторожа всей очереди и уборку на старте ведёт
    лидер — со своими условиями по хозяину операции.

    Каждый шаг в своей защите (`_maintenance_step`), как в круге лидера.
    """
    await _maintenance_step("fence_lost_ops", lambda: _fence_lost_ops(pool))
    await _maintenance_step(
        "enforce_owner_stops", lambda: _enforce_owner_stops(pool))
    try:
        # Канарейка по объёму: не-лидер берёт не больше потолка из
        # mass_rollout (по умолчанию 1; 0 — не брать новых, доиграть текущие).
        from services import mass_rollout as _rollout
        _cap = await _rollout.sharded_follower_cap(pool, _MAX_PARALLEL)
        await _process_pending(pool, bot, slot_cap=_cap)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.exception("op_worker error: %s", e)
    if tick % 3 == 0:
        await _maintenance_step("renew_leases", renew_leases)
        await _maintenance_step(
            "poller_alive", lambda: _obus_reg.mark_poller_alive(pool, _WORKER_ID))
    if tick % 6 == 0:
        await _maintenance_step(
            "watchdog_stale_mine", lambda: _watchdog_stale_mine(pool, bot))
        await _maintenance_step(
            "reconcile_in_operation", lambda: _reconcile_in_operation(pool))
    if tick % 360 == 0:
        await _maintenance_step(
            "watchdog_protective_failures",
            lambda: _watchdog_protective_failures(pool, bot, protective_seen))


async def _stand_down_after_lease_loss(
    pool: asyncpg.Pool, grace_s: float = 5.0,
) -> dict:
    """Отпустить работу, когда аренду исполнителя забрал другой процесс.

    ПОЧЕМУ ПРОПУСТИТЬ КРУГ НЕДОСТАТОЧНО. Гейт аренды в `run` закрывает НОВУЮ
    работу. Операции, уже запущенные здесь, живут своими asyncio-задачами и про
    аренду не знают — а новый держатель первым делом зовёт
    `_reset_stale_running`, для которого наши живые операции выглядят жертвами
    падения: он возвращает их в очередь и запускает заново, пока наши задачи
    ещё идут. Те же приглашения тем же людям, второй пост, второе сообщение.

    Хуже того, продление аренды АККАУНТОВ (`renew_leases`) стоит в цикле после
    гейта. Процесс, потерявший аренду исполнителя, перестаёт продлевать и
    аренды сессий — через TTL новый держатель законно забирает аккаунты, с
    которыми наши задачи работают прямо сейчас. Это AUTH_KEY_DUPLICATED, ровно
    та поломка, от которой аренда и защищает.

    ПОЧЕМУ НЕ ВОЗВРАЩАЕМ ОПЕРАЦИИ В ОЧЕРЕДЬ. Очередь с этой секунды чужая:
    UPDATE `WHERE status='running'` попал бы по строке, которую новый держатель
    уже перезапустил, и сбросил бы ЕГО живую операцию. Делаем только своё —
    гасим свои задачи и отпускаем свои аренды. Вернуть операции в очередь —
    дело держателя, у него для этого есть оба сторожа.

    ПОРЯДОК. Сначала гасим задачи, ПОТОМ отпускаем аренды аккаунтов: пока
    задача не свернулась, она ещё работает сессией, и отпустить аренду раньше
    значит отдать живую сессию новому держателю. В отличие от `shutdown`
    времени «дать закончиться самим» не даём — новый держатель уже
    перезапускает эти операции, и трёхчасовая рассылка докрутиться не может.

    `_shutting_down` НЕ ставим: аренду можно получить назад (держатель умрёт),
    и процесс обязан уметь продолжить. Идемпотентна — гейт срабатывает каждые
    `_POLL_INTERVAL` секунд, и на пустом процессе стоит ноль запросов.
    Никогда не бросает: исключение здесь остановило бы весь исполнитель.

    Возвращает {"stopped": N, "released": M} — для лога и тестов.
    """
    stopped = 0
    released = 0
    try:
        async with _active_lock:
            tasks = [t for t in _active_op_tasks if not t.done()]
            op_ids = sorted(_active_op_ids)
        async with _accounts_lock:
            have_accounts = bool(_accounts_in_use)
        if not tasks and not op_ids and not have_accounts:
            return {"stopped": 0, "released": 0}

        log.error(
            "op_worker: аренду исполнителя забрал другой процесс, а здесь ещё "
            "идут операции %s — гашу их и отпускаю аренды аккаунтов. Иначе "
            "новый держатель запустит те же операции поверх идущих (повторные "
            "реальные действия), а через TTL заберёт наши сессии "
            "(AUTH_KEY_DUPLICATED).", op_ids)

        if tasks:
            for t in tasks:
                if t not in _op_awaiting_child_cleanup and not t.done():
                    t.cancel()
            try:
                await asyncio.wait(tasks, timeout=max(0.0, float(grace_s)))
            except Exception as e:
                log_exc_swallow(log, f"op_worker: сворачивание задач при сдаче аренды: {e}")
            left = [t for t in tasks if not t.done()]
            if left:
                # ВТОРОЙ, ТОЖЕ ОГРАНИЧЕННЫЙ ШАНС. Пять секунд — не гарантия:
                # уборка исполнителя идёт через `_retrying_execute` (итог,
                # журнал целей, снятие предзаписи инвайта), а он повторяет
                # попытки с паузами. Один сетевой сбой БД в этот момент — и
                # уборка одной операции занимает десятки секунд. Ждать дольше
                # не страшно: аренды исполнителя у нас уже нет, работы мы не
                # берём, а TTL аренды — минуты.
                try:
                    await asyncio.wait(
                        left, timeout=min(30.0, max(0.0, float(grace_s)) * 5))
                except Exception as e:
                    log_exc_swallow(
                        log, f"op_worker: второй шанс свернуться при сдаче аренды: {e}")
                left = [t for t in tasks if not t.done()]
            stopped = sum(1 for t in tasks if t.done())
            if left:
                # ДОПУЩЕНИЕ ПОРЯДКА НЕ ВЫПОЛНИЛОСЬ. Весь смысл «сначала гасим
                # задачи, потом отпускаем аренды» в том, что после первого шага
                # сессией больше никто не работает. Здесь — работает: задача
                # жива, а её аренду мы сейчас снимем. Не снять нельзя (аренда
                # всё равно истечёт по TTL, а наша запись о занятости останется
                # висеть), но молчать об этом тем более нельзя: в отличие от
                # `shutdown`, где та же форма кода безопасна ровно потому, что
                # процесс умирает вместе с сессиями, здесь процесс ЖИВ. Два
                # процесса на одной сессии — это AUTH_KEY_DUPLICATED, та самая
                # поломка, от которой аренда и защищает. Раньше случай был
                # виден только в возвращаемом значении, которое `run`
                # отбрасывает, — то есть не виден никак.
                # Снимок под замком: множество живёт у идущих задач, и
                # перебирать его на горячую — RuntimeError внутри лога, из-за
                # которого снятие аренд ниже не состоялось бы вовсе.
                async with _accounts_lock:
                    _held_preview = sorted(int(a) for a in _accounts_in_use)
                log.error(
                    "op_worker: при сдаче аренды НЕ свернулись %d из %d задач "
                    "(операции %s) — их аренды аккаунтов %s снимаются, пока "
                    "задачи ещё работают сессиями. Это риск "
                    "AUTH_KEY_DUPLICATED: новый держатель вправе забрать "
                    "аккаунт немедленно.",
                    len(left), len(tasks), op_ids, _held_preview)
                _reliability_metric(
                    "infragram_executor_standdown_tasks_left_total", len(left))

        async with _accounts_lock:
            held = _abandon_provisionals_and_drain_confirmed_locked()
            _operation_account_locks.clear()
            _op_shares.clear()
            _guard_daily_admission_during_release_locked(held)
        if held:
            try:
                await _finish_daily_guarded_release(held)
                released = len(held)
            except Exception as e:
                log_exc_swallow(log, f"op_worker: снятие аренд при сдаче: {e}")

        _reliability_metric("infragram_executor_standdowns_total")
    except Exception as e:
        log_exc_swallow(log, f"op_worker: сдача аренды исполнителя: {e}")
    return {"stopped": stopped, "released": released}


async def shutdown(
    pool: asyncpg.Pool, grace_s: float = 10.0, bot: Bot | None = None,
) -> dict:
    """Свернуть воркер по SIGTERM, не оставив после себя сирот.

    ПОЧЕМУ ЭТО НУЖНО. Railway шлёт SIGTERM на каждом деплое, и до сих пор
    процесс просто закрывал пул поверх работающих операций. Последствий было
    два, и оба видел владелец.

    1. Флот замерзал до 15 минут. Аренда аккаунта (`op_lease_until`) снимается
       либо своим процессом, либо по TTL. Новый процесс чужой арендой не
       считается «своей»: `_WORKER_ID` содержит свежий uuid4, поэтому ветка
       «аренда наша собственная» в reset_stale_in_operation после рестарта НЕ
       срабатывает никогда. Аккаунты оставались `in_operation=TRUE` до
       истечения TTL, а операции, стартовавшие сразу после деплоя, упирались в
       «флот занят» и уходили в отложенный повтор (а через _ACCT_WAIT_MAX_MIN —
       в провал).
    2. Живая операция теряла единицу бюджета живучести. Она оставалась в
       'running', и на старте `_reset_stale_running` считал её жертвой падения:
       revive_count += 1. Три деплоя за время одной многочасовой рассылки — и
       здоровая операция помечалась ядовитой и падала в 'failed', ни разу не
       сломавшись. Бюджет живучести обязан тратиться на операции, которые
       РОНЯЮТ воркер, а не на наши собственные плановые рестарты.

    Поэтому плановая остановка возвращает свои операции в очередь САМА — с
    revive_count нетронутым — и снимает свои аренды сразу. Следующий процесс
    подхватывает работу с чистого листа и со свободным флотом.

    Идемпотентна и никогда не бросает: вызывается из finally при остановке,
    где исключение похоронило бы остаток уборки (закрытие пула и сессии бота).

    Возвращает {"requeued": N, "released": M} — для лога и тестов.
    """
    global _shutting_down
    _shutting_down = True
    # Тот же факт — в метрики: только по нему `note_write_cancelled` отличает
    # штатный выпуск (потеря есть, но тревоги быть не может — деплой на каждый
    # пуш) от передачи очереди и снятия зависшего прогона.
    try:
        from services import metrics as _m_sd

        _m_sd.set_shutting_down(True)
    except Exception:
        pass

    async with _active_lock:
        op_ids = sorted(_active_op_ids)
        tasks = [t for t in _active_op_tasks if not t.done()]
        health_claims = tuple(_active_health_shutdown_claims.items())

    # Даём задачам короткий шанс закончиться самим (исполнители проверяют
    # отмену между целями). Дольше ждать нельзя: платформа убьёт контейнер
    # по своему таймауту, и уборка не успеет отработать вовсе.
    if tasks:
        log.info("op_worker shutdown: жду %d активных операций до %.0fс", len(tasks), grace_s)
        try:
            await asyncio.wait(tasks, timeout=max(0.0, float(grace_s)))
        except Exception as e:
            log_exc_swallow(log, f"op_worker shutdown: ожидание задач: {e}")
        for t in tasks:
            if not t.done() and t not in _op_awaiting_child_cleanup:
                t.cancel()
        # ОТМЕНА — ЕЩЁ НЕ ОСТАНОВКА. `cancel()` только ставит отмену в
        # очередь цикла: до возврата из `shutdown` задача не получает
        # управления ни на миг. Её `finally` (отметка в журнале целей, запись
        # исхода, снятие предзаписи инвайта) выполнится позже — когда
        # `asyncio.run` в самом конце гасит оставшиеся задачи. А `main` к тому
        # моменту уже сделал `pool.close()`, то есть уборка доходит до записи
        # и упирается в закрытое соединение. Проверено на модели: со снимком
        # ДО выхода из цикла отметки нет, с этой паузой — есть.
        #
        # Цена именно здесь высокая: потерянная отметка «цель сделана» — это
        # повторное РЕАЛЬНОЕ действие на следующем прогоне, а прогон этот
        # гарантирован, мы сами возвращаем операции в очередь двумя строками
        # ниже. Автодеплой означает рестарт на каждый пуш.
        #
        # Пауза короткая и отдельная от `grace_s`: там мы ждали, пока
        # операция доработает, здесь — пока свернётся уже отменённая.
        _left = [t for t in tasks if not t.done()]
        if _left:
            try:
                await asyncio.wait(_left, timeout=_SHUTDOWN_CANCEL_GRACE_S)
            except Exception as e:
                log_exc_swallow(
                    log, f"op_worker shutdown: сворачивание отменённых задач: {e}")
            _still = sum(1 for t in _left if not t.done())
            if _still:
                log.warning(
                    "op_worker shutdown: %d задач не свернулись за %.1fс — их "
                    "уборка (отметки журнала, исходы) могла не записаться, и "
                    "повтор сделает эти цели второй раз",
                    _still, _SHUTDOWN_CANCEL_GRACE_S)

    # Кто успел закончиться — уже в терминальном статусе, и guard ниже их не
    # тронет. Возвращаем в очередь только те, что реально оборвались. Пауза
    # выше работает и на это: операция, успевшая записать свой исход, из
    # 'running' уже вышла, и запрос ниже её не поднимет.
    # Even a completed wrapper does not prove that its child saved its
    # receipt: child cleanup may time out. Only a task cancelled before
    # entering the dispatch wrapper is safe to hand off here.
    tracked_health_ids = {claim[0] for _, (claim, _) in health_claims}
    legacy_ids = [int(i) for i in op_ids if i not in tracked_health_ids]
    requeued = 0
    if legacy_ids:
        res = await _safe_execute(
            pool,
            # revive_count НЕ трогаем: это плановая остановка, а не падение.
            # done_items=0 — как на всех путях возврата в очередь: исполнитель
            # считает прогресс заново, пропуская уже взятые цели по
            # operation_log (иначе класс «done > total»).
            # claimed_by=$3: только СВОИ. Операцию, которую уже перехватил
            # другой исполнитель (наш пульс истёк), возврат в очередь отнял бы
            # у живого хозяина — и её взял бы третий: двойное исполнение.
            """UPDATE operation_queue
                  SET status='pending', started_at=NULL, done_items=0,
                      -- остановка воркера: следующий подхватит с чистого листа
                      acct_wait_since=NULL, claimed_by=NULL,
                      last_error=$2
                WHERE id = ANY($1::bigint[]) AND status='running'
                  AND claimed_by IS NOT DISTINCT FROM $3
                  AND op_type IS DISTINCT FROM 'check_accounts_health'""",
            legacy_ids,
            op_status.REQUEUE_ON_SHUTDOWN,
            _WORKER_ID,
            log_ctx="[shutdown_requeue]",
        )
        try:
            requeued = int(str(res).rsplit(" ", 1)[-1])
        except (TypeError, ValueError):
            requeued = 0

    from services.account_health_verdict import NO_DEFERRED_INTENT, NO_SAVED_RECEIPT
    for task, (claim, entered) in health_claims:
        if entered.is_set() or not task.cancelled() or claim[3] is None:
            continue
        res = await _safe_execute(
            pool,
            """UPDATE operation_queue
                  SET status='pending', started_at=NULL, claimed_by=NULL,
                      done_items=0, acct_wait_since=NULL, last_error=$5
                WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4
                  AND status='running' AND op_type='check_accounts_health'"""
            + NO_DEFERRED_INTENT + NO_SAVED_RECEIPT,
            *claim, op_status.REQUEUE_ON_SHUTDOWN,
            log_ctx="[shutdown_health_handoff]",
        )
        requeued += int(res == "UPDATE 1")

    # Общие подключения аккаунтов закрыть ДО снятия аренд: иначе следующий
    # держатель аренды подключится, пока наше ещё живо.
    try:
        from services import shared_sessions as _ss
        await asyncio.wait_for(_ss.close_all(), timeout=15.0)
    except Exception as e:
        log_exc_swallow(log, f"op_worker: закрытие общих подключений: {e}")

    # Снять СВОИ аренды немедленно, не дожидаясь TTL (см. пункт 1 выше).
    async with _accounts_lock:
        held = _abandon_provisionals_and_drain_confirmed_locked()
        _operation_account_locks.clear()
        _op_shares.clear()
        _guard_daily_admission_during_release_locked(held)
    if held:
        await _finish_daily_guarded_release(held)

    # Отпустить аренду исполнителя: следующий процесс берёт очередь сразу, а не
    # через полторы минуты. Railway шлёт SIGTERM на каждом деплое, и ожидание
    # TTL означало бы паузу очереди на каждом выпуске.
    await _rguard.release_executor_lease(pool, _WORKER_ID, retire=True)

    log.warning(
        "op_worker shutdown: %d операций возвращено в очередь, %d аккаунтов освобождено",
        requeued, len(held),
    )

    # ПОСЛЕДНИЙ СЛИВ ЗАЩИТНЫХ ТРЕВОГ. Счётчики защиты живут в памяти процесса,
    # а сторож, доносящий их владельцу словами, ходит раз в ~5 минут. Значит
    # сбой защитной записи, случившийся в последние минуты перед остановкой,
    # не доезжал до владельца НИКОГДА: процесс умирал вместе со счётчиками.
    # А сбои эти как раз к остановке и тяготеют — рестарт платформы давит на
    # базу, и `_reset_stale_running` на старте пишет в неё первым делом.
    #
    # Спама не будет: окно анти-повтора у этих тревог лежит в БД
    # (`notify_dedup_ok`, 3 часа) и рестарт переживает, поэтому база отсчёта
    # здесь пустая — «доложи всё, о чём ещё не докладывали».
    #
    # Стоит ПОСЛЕ возврата операций и снятия аренд и ограничено по времени:
    # уборка важнее тревоги, а платформа убьёт контейнер по своему таймауту.
    if bot is not None:
        try:
            await asyncio.wait_for(
                _watchdog_protective_failures(pool, bot, {}),
                timeout=_SHUTDOWN_ALERT_FLUSH_S)
        except Exception as e:
            log_exc_swallow(log, f"op_worker shutdown: слив защитных тревог: {e}")

    return {"requeued": requeued, "released": len(held)}


# Предел обхода цепочки повторов. Источник правды — operation_bus, здесь только
# псевдоним: два независимых числа разошлись бы молча.
_RETRY_CHAIN_MAX = _obus_reg.RETRY_CHAIN_MAX


async def journal_op_ids(pool: asyncpg.Pool, op_id: int) -> list[int]:
    """Операции, чей журнал относится к этой работе: сама, предки и потомки-повторы.

    ЗАЧЕМ. Все три ключа идемпотентности (`completed_targets`,
    `settled_targets`, `completed_steps`) читают operation_log ПО op_id. Пока
    повтор — это возврат той же строки очереди в pending, ключ тот же и всё
    сходится. Но кнопка «Повторить» ставит НОВУЮ операцию с новым id: журнал у
    неё пустой, и исполнитель честно проходит весь список целей заново.

    Для владельца это выглядит так: рассылка встала на 203 адресатах из 380, он
    жмёт «Повторить» — и 203 человека получают ВТОРОЕ одинаковое сообщение.
    Самая заметная спам-сигнатура, ровно та, от которой журнал и защищает.
    Для постинга — второй пост в каналах, которые его уже получили; для
    создания каналов — второй комплект каналов.

    Связь между повтором и оригиналом в данных уже была: `retry_of_op` в params
    ставит operation_bus.submit_retry_failed. Её никто не читал — теперь по ней
    и идём, причём в обе стороны: исходная операция остаётся недоведённой
    навсегда, и второе нажатие «Повторить» на ней ставит повтор, который обязан
    видеть работу первого повтора, а не только предка.

    Обход и его пределы живут в operation_bus.retry_family_ids — там же, где
    единственная функция, собирающая params повтора.

    НЕ ПРОЧИТАЛИ ЦЕПОЧКУ — НЕ РАБОТАЕМ. Раньше здесь был fail-open: «работаем
    по своему журналу, то есть как раньше». Но «как раньше» для повтора — это
    ПУСТОЙ журнал, то есть «ничего не сделано», и двери идемпотентности,
    которые сами давно fail-closed (`_journal_fetch` не отдаёт пустой список,
    а бросает), получали пустоту без всякой ошибки: ключ врал, а дверь
    отрабатывала честно. Цена ровно та, из-за которой эта функция и появилась:
    203 человека получают второе одинаковое сообщение, канал — второй пост,
    приглашённый — второе приглашение.

    Поэтому читаем строгим режимом: один повтор на каждый запрос (блип лечится
    им), а если и он не прошёл — `JournalUnreadable`. Это не падение прогона:
    `_classify_op_error` относит его к 'retry', операция уходит на обычный
    повтор с отсрочкой и доработает позже. Отсрочка дешевле дубля.
    """
    try:
        return await _obus_reg.retry_family_ids(pool, op_id, strict=True)
    except _obus_reg.RetryChainUnreadable as e:
        report_error(e, extra={"context": f"op_worker_journal_chain op={op_id}"})
        log.error(
            "op_worker: цепочка повторов op=%s не прочитана (%s) — операция "
            "уйдёт на повтор, иначе повторила бы уже сделанное", op_id, e,
        )
        _reliability_metric(
            "infragram_journal_read_failures_total", where="retry_chain")
        raise JournalUnreadable(
            "журнал целей недоступен, прогон отложен до повтора") from e


async def completed_targets(
    pool: asyncpg.Pool, op_id: int, *, family_ids: list[int] | None = None,
) -> set[str]:
    """Цели операции, уже отработанные УСПЕШНО (operation_log, status='ok').

    Нужно для идемпотентности повторов. Повтор операции — и автоматический
    (_maybe_requeue после FloodWait/сети), и ручной — запускает исполнителя
    заново с done_items=0, и тот проходит ВЕСЬ список целей сначала. Для
    постинга это вторая публикация в канал, который уже получил пост: мусор в
    канале, сожжённый лимит аккаунта и лишний повод для флуда — то есть прямой
    удар по анти-детекту.

    Пустое множество на первом прогоне (журнал ещё пуст), поэтому вызов
    безопасен и там, где повтора не было. А вот пустое множество ИЗ-ЗА СБОЯ
    означало бы «ничего не сделано» и повтор всей рассылки, поэтому читаем
    через `_journal_fetch`: он повторяет запрос и, не прочитав, бросает —
    операция уходит на обычный повтор (см. его докстринг).

    Ключ — ровно та строка, которую исполнитель пишет в operation_log.target;
    сравнивать имеет смысл только внутри одного исполнителя, где ключ
    канонический (см. комментарий про retry_targets в services/operation_bus.py).
    """
    rows = await _journal_fetch(
        pool,
        "SELECT DISTINCT target FROM operation_log "
        " WHERE op_id = ANY($1::bigint[]) AND status='ok' AND target IS NOT NULL"
        + _obus_reg.REAL_TARGET_SQL,
        await journal_op_ids(pool, op_id) if family_ids is None else family_ids,
        log_ctx=f"[completed_targets op={op_id}]", where="completed_targets",
    )
    return {str(r["target"]) for r in (rows or []) if r["target"]}


async def _created_channel_ids(pool: asyncpg.Pool, op_id: int) -> list[int]:
    """Telegram id каналов, созданных операцией (включая прогоны до повтора).

    Источник — журнал шагов: успешный шаг создания пишет «channel_id=<id>».
    Никогда не бросает.
    """
    rows = await _safe_fetch(
        pool,
        "SELECT message FROM operation_log "
        " WHERE op_id = ANY($1::bigint[]) AND status='ok' AND step_num IS NOT NULL"
        " ORDER BY step_num",
        await journal_op_ids(pool, op_id),
        log_ctx=f"[created_channel_ids op={op_id}]",
    )
    out: list[int] = []
    for r in rows or []:
        m = re.search(r"channel_id=(-?\d+)", str(r["message"] or ""))
        if m and int(m.group(1)) not in out:
            out.append(int(m.group(1)))
    return out


async def completed_steps(pool: asyncpg.Pool, op_id: int) -> set[int]:
    """Номера шагов операции, уже отработанных УСПЕШНО (operation_log.step_num).

    Третий ключ идемпотентности — для операций, где у цели НЕТ устойчивого
    имени. Массовое создание каналов даёт всем элементам пакета одно и то же
    название (режим «одно имя на все»), а в SEO-режиме имена генерируются,
    поэтому `completed_targets` там либо пропустил бы весь пакет после первого
    элемента, либо не совпал бы ни с чем. Номер шага — позиция в пакете —
    устойчив по построению: цикл всегда идёт range(count) в том же порядке и с
    теми же params.

    Зачем это нужно. Создание необратимо. Повтор операции (сброс зависшей,
    таймаут, сетевой сбой) начинает пакет заново и создаёт ВТОРОЙ комплект
    каналов: лишние ресурсы в аккаунте, сожжённый дневной лимит создания и
    прямой риск бана — Telegram смотрит на темп создания.

    Пустое множество на первом прогоне. Сбой чтения — не пустое множество, а
    отказ: он уводит операцию на повтор, а не на второй комплект каналов
    (см. `_journal_fetch`).
    """
    rows = await _journal_fetch(
        pool,
        "SELECT DISTINCT step_num FROM operation_log "
        " WHERE op_id = ANY($1::bigint[]) AND status='ok' AND step_num IS NOT NULL",
        await journal_op_ids(pool, op_id),
        log_ctx=f"[completed_steps op={op_id}]", where="completed_steps",
    )
    out: set[int] = set()
    for r in (rows or []):
        try:
            out.add(int(r["step_num"]))
        except (KeyError, TypeError, ValueError, IndexError):
            continue
    return out


# Метка аккаунта в строке успеха фабрики ботов: по ней повтор восстанавливает,
# сколько ботов уже создал каждый аккаунт (см. _bot_factory_made_by_acc).
_BF_ACC_MARK = "аккаунт #"
_BF_ACC_MARK_RE = re.compile(r"аккаунт #(\d+)")
# Сколько фабрика вправе ждать суточный лимит BotFather отсрочками. Дольше —
# закрываемся честным итогом: аккаунт, который не отпускает лимит третьи сутки,
# ждать дальше незачем, а бесконечные отсрочки выглядели бы вечной операцией.
_BF_DEFER_MAX_AGE_S = 72 * 3600
# Сколько обычных ошибок диалога подряд терпим от одного аккаунта в прогоне.
_BF_ACC_MAX_ERRORS = 2


async def _bot_factory_made_by_acc(pool: asyncpg.Pool, op_id: int) -> dict[int, int]:
    """Сколько ботов уже создал каждый аккаунт в этой работе — по журналу.

    Потолок «ботов на аккаунт» обязан пережить повтор операции. Без этого
    повтор (отсрочка до конца лимита BotFather, сброс зависшей, деплой)
    начинал счёт с нуля, и аккаунт, уже сделавший свою квоту, получал её
    второй раз — ровно то, на что жаловался владелец («указал 2, создалось 5»).

    Читается СТРОГО (`_journal_fetch`): пустой ответ на сбое базы означал бы
    «никто ещё ничего не создал». Строки без метки (журнал до этой правки)
    не считаются — это недосчёт в сторону старого поведения, не перебор.
    """
    rows = await _journal_fetch(
        pool,
        "SELECT step_num, message FROM operation_log "
        " WHERE op_id = ANY($1::bigint[]) AND status='ok' AND step_num IS NOT NULL",
        await journal_op_ids(pool, op_id),
        log_ctx=f"[bot_factory_made_by_acc op={op_id}]", where="bot_factory_made_by_acc",
    )
    by_step: dict[int, int] = {}
    for r in (rows or []):
        try:
            m = _BF_ACC_MARK_RE.search(str(r["message"] or ""))
            if m:
                by_step[int(r["step_num"])] = int(m.group(1))
        except (KeyError, TypeError, ValueError, IndexError):
            continue
    out: dict[int, int] = {}
    for acc_id in by_step.values():
        out[acc_id] = out.get(acc_id, 0) + 1
    return out


async def _bot_factory_may_defer(pool: asyncpg.Pool, op_id: int) -> bool:
    """Можно ли отложить фабрику до конца лимита BotFather, а не закрывать.

    Не дольше `_BF_DEFER_MAX_AGE_S` от создания операции. Не прочитали возраст —
    не откладываем: честный итог лучше вечной отсрочки.
    """
    age = await _safe_fetchval(
        pool,
        "SELECT EXTRACT(EPOCH FROM (now() - created_at)) FROM operation_queue WHERE id=$1",
        op_id, log_ctx=f"[bot_factory_may_defer op={op_id}]")
    try:
        return age is not None and float(age) < _BF_DEFER_MAX_AGE_S
    except (TypeError, ValueError):
        return False


def _bf_human_wait(seconds: int) -> str:
    h, rem = divmod(max(0, int(seconds)), 3600)
    m = rem // 60
    return f"{h} ч {m} мин" if h else f"{m} мин"


async def settled_targets(pool: asyncpg.Pool, op_id: int) -> dict[str, str]:
    """Цели, по которым вопрос уже ЗАКРЫТ, и чем именно: {цель: 'ok' | 'skip'}.

    Пара к `completed_targets`, но для рассылок в личные сообщения, где
    «сделано» — это два разных исхода. `ok` — сообщение доставлено. `skip` —
    получатель недостижим навсегда: закрытые ЛС, чёрный список, удалённый
    аккаунт. Повторять ни то, ни другое нельзя, но по разным причинам: первое
    даст человеку ВТОРОЕ одинаковое сообщение (самая заметная спам-сигнатура,
    от которой операция уже защищается внутри одного прогона, схлопывая дубли
    в списке), второе — ещё одну неудачную попытку контакта, а их череда сама
    по себе ведёт к PeerFlood. Ровно так же отбирает получателей dm_engine для
    кампаний: `dm_campaign_log` со статусами sent/blocked/skip.

    Когда у цели есть обе записи (упала на одном аккаунте, прошла на другом),
    выигрывает 'ok': вопрос закрыт успехом.

    Пустой словарь на первом прогоне, поэтому вызов безопасен и там, где
    повтора не было. На СБОЕ чтения словарь не пустой, а исключение: пустой
    означал бы «никому ещё не отправлено» и второе сообщение каждому, кто уже
    получил первое (см. `_journal_fetch`).
    """
    rows = await _journal_fetch(
        pool,
        "SELECT DISTINCT ON (target) target, status FROM operation_log "
        " WHERE op_id = ANY($1::bigint[]) AND status IN ('ok','skip') "
        "   AND target IS NOT NULL "
        + _obus_reg.REAL_TARGET_SQL +
        " ORDER BY target, (status='ok') DESC",
        await journal_op_ids(pool, op_id),
        log_ctx=f"[settled_targets op={op_id}]", where="settled_targets",
    )
    # Разбор строк — защищённый: неожиданная форма строки не должна ронять
    # рассылку, ради которой журнал и читается. Это про РАЗБОР; недоступность
    # самого журнала разбирается дверью выше и ведёт к повтору операции.
    out: dict[str, str] = {}
    for r in (rows or []):
        try:
            target, status = r["target"], r["status"]
        except (KeyError, TypeError, IndexError):
            continue
        if target:
            out[str(target)] = str(status)
    return out


# Отметка успеха в operation_log у действий, где единица работы — пара
# (аккаунт, цель): её пишет исполнитель (bulk_join — «joined», bulk_leave —
# «left»). Действие без отметки читается только по operation_audit.
_ACCOUNT_TARGET_OK_MARK: dict[str, str] = {"join": "joined", "leave": "left"}


async def completed_account_targets(
    pool: asyncpg.Pool, op_id: int, action: str
) -> set[tuple[int, str]]:
    """Пары (аккаунт, цель), уже отработанные УСПЕШНО в этой операции.

    Пара к `completed_targets`, но для операций, где единица работы — не цель
    сама по себе, а цель В ИСПОЛНЕНИИ КОНКРЕТНОГО АККАУНТА. Массовое вступление
    ведёт в один и тот же канал СО ВСЕХ аккаунтов: пропустить ссылку целиком
    потому, что в канал вошёл аккаунт A, значит не завести туда аккаунт B и
    молча недоделать работу. Поэтому ключ здесь составной.

    ЗАЧЕМ ЭТО НУЖНО. Повтор операции — и автоматический (`_maybe_requeue` после
    сетевой ошибки или флуда), и после сброса зависшей — запускает исполнителя
    заново с done_items=0, и тот проходит ВЕСЬ список целей сначала. Для
    вступления это повторный joinChannel туда, где аккаунт уже состоит: Telegram
    считает его в лимит вступлений и в давление, ведущее к PEER_FLOOD, а
    дневной счётчик аккаунта выгорает на работе, которая уже сделана. То есть
    повтор после сетевого блипа сам по себе поднимал риск бана — ровно то, от
    чего защищает весь пейсинг вокруг.

    Источников два, и пара считается сделанной, если она есть хотя бы в одном.
    `operation_audit` хранит operation_id, account_id и target каждого
    успешного действия. `operation_log` тоже хранит acc_id, и исполнитель пишет
    в него отметку успеха («joined», «left») раньше, чем строку аудита: между
    ними ещё счётчик операции. Падение процесса в этом промежутке оставляло
    отметку в журнале без строки аудита, и повтор снова звал joinChannel по
    уже сделанной паре (найдено нагрузочным прогоном R6). Поэтому журнал
    читается тоже — по отметке успеха этого действия (`_ACCOUNT_TARGET_OK_MARK`).

    Пустое множество на первом прогоне, поэтому вызов безопасен и там, где
    повтора не было. А вот на СБОЕ чтения пустого множества больше нет: оно
    означало «ни один канал ещё не взят» и повторный joinChannel по всему
    списку, то есть лишний расход лимита и давление к PEER_FLOOD. Теперь
    дверь отказывается отвечать, и операция уходит на повтор
    (см. `_journal_fetch`).
    """
    rows = await _journal_fetch(
        pool,
        "SELECT account_id, target FROM operation_audit "
        " WHERE operation_id=$1 AND action=$2 AND result='success' "
        "   AND account_id IS NOT NULL AND target IS NOT NULL "
        "UNION "
        "SELECT acc_id, target FROM operation_log "
        " WHERE op_id=$1 AND status='ok' AND message=$3 "
        "   AND acc_id IS NOT NULL AND target IS NOT NULL"
        + _obus_reg.REAL_TARGET_SQL,
        op_id,
        action,
        _ACCOUNT_TARGET_OK_MARK.get(action, ""),
        log_ctx=f"[completed_account_targets op={op_id}]", where="completed_account_targets",
    )
    return {(int(r["account_id"]), str(r["target"])) for r in (rows or [])}


async def _is_cancelled(pool: asyncpg.Pool, op_id: int) -> bool:
    """Check if operation was cancelled by user.

    Uses a 5-second in-memory cache to avoid hammering the DB in tight loops.
    """
    now = time.monotonic()
    cached = _cancel_cache.get(op_id)
    if cached is not None:
        result, checked_at = cached
        if now - checked_at < _CANCEL_CACHE_TTL:
            return result
    # Прямой запрос (не _safe_fetchrow): нам нужно ОТЛИЧИТЬ «строки нет» (операция
    # удалена) от «ошибка БД». _safe_fetchrow в обоих случаях вернул бы None.
    try:
        row = await pool.fetchrow(
            "SELECT status FROM operation_queue WHERE id=$1", op_id)
    except Exception as e:
        # Транзиентная ошибка БД: НЕ трактуем как отмену — рвать живую операцию
        # из-за сетевого блипа опаснее, чем разок не заметить отмену (заметим на
        # следующей проверке). Отдаём прошлый кэш либо «не отменена».
        log.warning("op_worker is_cancelled op=%d DB error: %s", op_id, e)
        return cached[0] if cached is not None else False
    # Строки НЕТ = операция удалена владельцем → задача обязана остановиться.
    # Раньше row=None давал False, и удалённая операция доигрывала до конца
    # (жалоба: «исполняются давно удалённые/отменённые операции»). Решение — в
    # op_status.stop_requested: одна дверь на всех читателей отмены, потому что
    # strike_engine и dm_engine повторяли здесь же починенную ошибку.
    result = op_status.stop_requested(row)
    _cancel_cache[op_id] = (result, now)
    return result


async def _recover_claimed_dispatch(
    pool, op_id: int, owner_id: int, claimed_at, *,
    where: str, last_error: str | None = None,
) -> None:
    """Release only this attempt, preserving owner controls after uncertainty."""
    # The owner can pause, require approval or move the schedule while the
    # handler finishes or while an admission read is unavailable. Decide and
    # write in one statement so we never park a paused job in pending.
    await _retrying_execute(
        pool,
        "UPDATE operation_queue SET "
        "status=CASE WHEN pause_requested THEN 'paused' "
        "WHEN requires_approval THEN 'waiting_approval' ELSE 'pending' END,"
        "started_at=NULL,claimed_by=NULL,acct_wait_since=NULL,"
        "scheduled_for=CASE WHEN pause_requested OR requires_approval THEN scheduled_for "
        "ELSE GREATEST(scheduled_for,now()+interval '10 seconds') END,"
        "last_error=COALESCE($5::text,last_error) "
        "WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4 AND status='running'",
        op_id, owner_id, _WORKER_ID, claimed_at, last_error,
        log_ctx=f"[{where} op={op_id}]", where=where,
    )


async def _admit_claimed_dispatch(pool, row: dict) -> bool:
    """Check the exact reserved attempt after preparation, before its handler."""
    op_id, owner_id, claimed_at = row["id"], row["owner_id"], row["dispatch_claimed_at"]
    scope = "id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4"
    args = (op_id, owner_id, _WORKER_ID, claimed_at)
    try:
        async with pool.acquire() as conn, conn.transaction():
            current = await conn.fetchrow(
                "SELECT pause_requested,requires_approval,scheduled_for>now() AS deferred "
                f"FROM operation_queue WHERE {scope} AND status='running' FOR UPDATE", *args,
            )
            if current is None:
                return False
            if current["pause_requested"]:
                next_status = "paused"
            elif current["requires_approval"]:
                next_status = "waiting_approval"
            elif current["deferred"]:
                next_status = "pending"
            else:
                return True
            await conn.execute(
                "UPDATE operation_queue SET status=$5,started_at=NULL,claimed_by=NULL,acct_wait_since=NULL "
                f"WHERE {scope} AND status='running'", *args, next_status,
            )
            return False
    except Exception:
        # Never dispatch on uncertainty. Defer only our exact attempt, without
        # changing retry history or overwriting another process's claim.
        log_exc_swallow(log, f"op_worker: допуск к исполнению не подтверждён op={op_id}")
        await _recover_claimed_dispatch(
            pool, op_id, owner_id, claimed_at, where="dispatch_admit_retry",
        )
        return False


_OwnerHealthClaim = tuple[int, int, _HealthClaimStamp]


async def _restore_unconfirmed_health_claim(pool, ticket: _OwnerHealthClaim) -> bool:
    """Clear only the fast-path attempt that we know never reached a handler."""
    op_id, owner_id, claimed_at = ticket
    try:
        async with pool.acquire(timeout=0.12) as conn:
            async with conn.transaction():
                await conn.execute("SET LOCAL statement_timeout = '200ms'", timeout=0.12)
                # Lock even an apparently pending row: an earlier COMMIT can
                # still be in flight while an unlocked read sees its old state.
                await conn.fetchval(
                    "SELECT id FROM operation_queue WHERE id=$1 AND owner_id=$2 FOR UPDATE",
                    op_id, owner_id, timeout=0.25,
                )
                await conn.execute(
                    "UPDATE operation_queue SET "
                    "status=CASE WHEN pause_requested THEN 'paused' "
                    "WHEN requires_approval THEN 'waiting_approval' ELSE 'pending' END,"
                    "started_at=NULL,claimed_by=NULL,acct_wait_since=NULL "
                    "WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4 "
                    "AND status='running' AND op_type='check_accounts_health'",
                    op_id, owner_id, _WORKER_ID, claimed_at, timeout=0.25,
                )
    except Exception:
        # The exact predicate makes retries safe if the update itself committed
        # without acknowledgement. Keep the ticket and never dispatch from it.
        log.warning("owner health dispatch: claim reconciliation unconfirmed", exc_info=True)
        return False
    return True


async def _process_pending(pool: asyncpg.Pool, bot: Bot,
                           slot_cap: int | None = None,
                           *, factory_hint_ids: list[int] | None = None,
                           health_hint_ids: list[int] | None = None) -> _OwnerHealthClaim | None:
    """Разобрать очередь. slot_cap — потолок операций процесса ниже
    _MAX_PARALLEL (канарейка горизонтального исполнителя для не-лидера).

    The health path alone may return one exact unconfirmed claim to reconcile;
    no handler is started for it until a subsequent ordinary claim.
    """
    if _shutting_down:
        return
    if health_hint_ids is not None and (not health_hint_ids or factory_hint_ids is not None):
        return
    # Режим совместной работы на аккаунте (/fleet_parallel) живёт в базе:
    # перечитываем не чаще раза в полминуты, сбой чтения ничего не меняет.
    if health_hint_ids is None:
        try:
            from services import shared_sessions as _ss
            await _ss.refresh_from_db(pool)
        except Exception:
            pass
    async with _active_lock:
        active_now = frozenset(_active_op_ids)
        available_slots = _MAX_PARALLEL - len(active_now)
        if slot_cap is not None:
            available_slots = min(available_slots, slot_cap - len(active_now))

    if available_slots <= 0:
        return

    candidate_window = max(
        available_slots * (_MAX_PARALLEL_PER_OWNER + 1), available_slots
    )

    # ПАУЗА ВЛАДЕЛЬЦА ПЕРЕЖИВАЕТ РЕСТАРТ. «Пауза» переводит pending → paused, а
    # идущую операцию сознательно не трогает (прервать её без чекпоинта — это
    # пере-прогон и дубли реальных действий). Но текущий проход заканчивается
    # сам: деплой Railway, сброс зависшей, отсрочка по флуд-паузе — и все эти
    # пути возвращают операцию со status='pending'. Дальше поллер запускал её
    # ЗАНОВО, то есть аварийный тормоз отпускался ровно там, где операцию
    # наконец можно было остановить безопасно. Намерение владельца живёт в
    # pause_requested, и здесь оно наконец применяется.
    if factory_hint_ids is None and health_hint_ids is None:
        await _safe_execute(
            pool,
            "UPDATE operation_queue SET status='paused', acct_wait_since=NULL "
            "WHERE status='pending' AND pause_requested",
            log_ctx="[apply_pause_requested]")

    # Атомарно захватить задачи с учетом реальной per-owner параллельности.
    # Иначе лишние задачи одного владельца получают status='running', но фактически
    # стоят внутри semaphore и выглядят для пользователя как зависшие.
    #
    # ПОЧЕМУ ИСКЛЮЧАЮТСЯ АКТИВНЫЕ В ЭТОМ ПРОЦЕССЕ (active_now). Задача возвращает
    # операцию в очередь ИЗНУТРИ себя: отсрочка по флуду, нехватка аккаунтов,
    # открытая цепь предохранителя — все три ставят status='pending' и делают
    # return, а освобождение аккаунтов и выписка из _active_op_ids происходят
    # позже, в finally. Между этими моментами есть await'ы (уведомление
    # владельцу уходит в сеть), то есть окно в сотни миллисекунд, а то и секунды.
    #
    # Поллер крутится в том же цикле раз в 10с и видел такую операцию как
    # обычную ожидающую. Тогда она запускалась ВТОРОЙ раз, пока первая задача
    # ещё доигрывала, и дальше ломалось всё подряд: finally старой задачи
    # освобождал аккаунты ПОД новым прогоном (in_operation=FALSE на живых
    # сессиях — их тут же подхватывали прогрев/призрак/ротация, а это
    # AUTH_KEY_DUPLICATED), и выписывал из _active_op_ids чужой теперь op_id —
    # после чего сторож зависших считал новый прогон брошенным и сбрасывал его
    # по таймауту, а алерт слал владельцу ложное «застряла».
    #
    # Дешевле всего закрыть это на входе: пока задача не отпустила операцию,
    # она не кандидат.
    #
    # ПОЧЕМУ РАНГ СЧИТАЕТСЯ ДО ОКНА, А НЕ ПОСЛЕ. Раньше окно кандидатов бралось
    # как «самые старые N ожидающих» и только ПОТОМ внутри него считался ранг по
    # владельцу. Окно маленькое (слоты × (лимит+1), по умолчанию 32), и один
    # владелец с очередью длиннее окна занимал его целиком. Проверено на живом
    # Postgres тем самым запросом: 100 ожидающих операций владельца A и одна
    # операция владельца B → взято 3 (все A), операция B не попадала в выборку
    # ВООБЩЕ, а пять слотов воркера из восьми простаивали.
    #
    # То есть ограничение «не больше N операций на владельца», которое ради
    # честного дележа и введено, работало ровно наоборот: длинная очередь одного
    # клиента закрывала воркер для всех остальных, пока не рассосётся. Массовые
    # операции идут часами — это дни ожидания для соседа.
    #
    # Теперь ранг считается по ВСЕЙ очереди ожидающих, и в окно попадают только
    # те операции, что реально имеют право на запуск: не больше лимита на
    # владельца. Цена — полный проход по ожидающим на каждый тик; замер на живой
    # базе: 50 000 ожидающих в 500 владельцах — 37 мс против 22 мс у старого
    # запроса, при тике раз в 10 секунд.
    _claim_sql = (
        """WITH owner_running AS (
               SELECT owner_id, COUNT(*)::int AS running_count
               FROM operation_queue
               WHERE status = 'running'
               GROUP BY owner_id
           ),
           ranked AS (
               SELECT oq.id,
                      oq.created_at,
                      ROW_NUMBER() OVER (
                          PARTITION BY oq.owner_id
                          ORDER BY oq.created_at ASC, oq.id ASC
                      ) AS owner_pending_rank,
                      COALESCE(owner_running.running_count, 0) AS running_count
               FROM operation_queue oq
               LEFT JOIN owner_running ON owner_running.owner_id = oq.owner_id
               WHERE oq.status = 'pending'
                 AND (oq.scheduled_for IS NULL OR oq.scheduled_for <= now())
                 AND (oq.requires_approval IS NOT TRUE)
                 -- Заказанную паузу применяет запрос выше; это условие
                 -- закрывает гонку между ним и отбором.
                 AND (oq.pause_requested IS NOT TRUE)
                 -- Забаненный владелец ничего нового не запускает: операции
                 -- ждут в очереди и пойдут после разбана (services/platform_ban).
                 AND NOT EXISTS (SELECT 1 FROM platform_users pu
                                  WHERE pu.user_id = oq.owner_id
                                    AND pu.is_banned IS TRUE)
                 -- Операция, которую ЭТОТ процесс ещё доигрывает, не кандидат,
                 -- даже если в БД она уже 'pending'. См. комментарий ниже: без
                 -- этого условия поллер запускал её второй раз, пока первая
                 -- задача не дошла до своего finally.
                 AND ($4::bigint[] IS NULL OR oq.id != ALL($4::bigint[]))
           ),
           candidates AS (
               SELECT id, created_at
               FROM ranked
               WHERE running_count + owner_pending_rank <= $2
               ORDER BY created_at ASC, id ASC
               LIMIT $3
           ),
           normal_head AS (
               SELECT id FROM candidates ORDER BY created_at ASC, id ASC LIMIT $1
           ),
           first_eligible AS (
               SELECT id FROM candidates ORDER BY created_at ASC, id ASC LIMIT 1
           ),
           picked AS (
               SELECT oq.id
               FROM operation_queue oq
               JOIN candidates ON candidates.id = oq.id
               WHERE oq.status = 'pending'
                 AND (oq.scheduled_for IS NULL OR oq.scheduled_for <= now())
                 AND oq.requires_approval IS NOT TRUE AND oq.pause_requested IS NOT TRUE
                 AND ($6::bigint[] IS NULL OR (
                     oq.id=ANY($6) AND oq.id IN (SELECT id FROM normal_head)
                     AND EXISTS (SELECT 1 FROM executor_lease l WHERE l.id=1
                                  AND l.worker_id=$5 AND l.expires_at>now())
                     AND oq.op_type='bulk_create_channels' AND oq.total_items BETWEEN 1 AND 50
                     AND COALESCE(oq.params->>'username_template','')=''
                     AND COALESCE(oq.params->>'username_pattern','')=''
                     AND COALESCE(oq.params->>'first_post','')=''
                     AND COALESCE(oq.params->>'pin_first_post','false')='false'
                     AND COALESCE(oq.params->>'seed_count','0')='0'
                     AND COALESCE(oq.params->>'engage_count','0')='0'
                     AND NOT (oq.params ?| ARRAY['strict_usernames','ordered_name_plan'])
                 ))
                 AND ($7::bigint[] IS NULL OR (
                     oq.id=ANY($7) AND oq.id IN (SELECT id FROM first_eligible)
                     AND EXISTS (SELECT 1 FROM executor_lease l WHERE l.id=1
                                  AND l.worker_id=$5 AND l.expires_at>statement_timestamp()
                                  FOR SHARE)
                     AND oq.op_type='check_accounts_health'
                     AND oq.scheduled_for IS NULL AND oq.started_at IS NULL
                     AND COALESCE(oq.retry_count,0)=0
                     AND oq.params->'check_spambot'='false'::jsonb
                     AND COALESCE(oq.params->'cross_owner','false'::jsonb)='false'::jsonb
                     AND CASE WHEN jsonb_typeof(oq.params)='object'
                          THEN oq.params - ARRAY['account_ids','check_spambot','cross_owner']='{}'::jsonb
                          ELSE FALSE END
                     AND CASE WHEN jsonb_typeof(oq.params->'account_ids')='array'
                          THEN jsonb_array_length(oq.params->'account_ids') = oq.total_items
                               AND oq.total_items BETWEEN 1 AND 32
                               AND NOT EXISTS (
                                   SELECT 1 FROM jsonb_array_elements(oq.params->'account_ids') a(value)
                                   WHERE NOT CASE WHEN a.value::text ~ '^[1-9][0-9]{0,18}$'
                                       THEN a.value::text::numeric < 9223372036854775808
                                       ELSE FALSE END
                               )
                          ELSE FALSE END
                 ))
               ORDER BY candidates.created_at ASC, oq.id ASC
               LIMIT $1
               FOR UPDATE OF oq SKIP LOCKED
           )
           UPDATE operation_queue
           SET status = 'running', started_at = now(), claimed_by = $5
           WHERE id IN (SELECT id FROM picked)
           RETURNING id, owner_id, op_type, params, started_at AS dispatch_claimed_at""")
    _claim_args = (
        available_slots,
        _MAX_PARALLEL_PER_OWNER,
        candidate_window,
        (list(active_now) or None),
        _WORKER_ID,
        factory_hint_ids,
        health_hint_ids,
    )
    # Несколько исполнителей (OP_SHARDED_EXECUTOR) отбирают одним и тем же
    # запросом. Лимит на владельца при этом не превышается и без отдельной
    # блокировки: одновременные отборы видят одни и те же первые N ожидающих
    # владельца, и FOR UPDATE SKIP LOCKED отдаёт каждую строку одному из них
    # (проверено на живой базе: test_sharded_executor_postgres).
    if health_hint_ids is None:
        rows = await _safe_fetch(pool, _claim_sql, *_claim_args)
    else:
        # Optional work must not wait for a saturated pool or a blocked
        # queue query. Roll back in the transaction on a statement timeout;
        # do not cancel the whole claim across its COMMIT boundary.
        claimed = []
        committed_rows = None
        try:
            async with pool.acquire(timeout=0.12) as conn:
                async with conn.transaction():
                    await conn.execute("SET LOCAL statement_timeout = '200ms'", timeout=0.12)
                    claimed = await conn.fetch(_claim_sql, *_claim_args, timeout=0.25)
                committed_rows = claimed
        except Exception as exc:
            if committed_rows is None:
                if claimed:
                    log.warning("owner health dispatch: unconfirmed claim commit; deferring to poll",
                                exc_info=True)
                    row = claimed[0]
                    return row["id"], row["owner_id"], row["dispatch_claimed_at"]
                if isinstance(exc, (TimeoutError, asyncpg.QueryCanceledError)):
                    return
                raise
            # The pool's release/reset uses the acquisition timeout too.
            # A confirmed commit survives a release error; run those exact
            # rows instead of leaving them falsely marked as running.
            log.warning("owner health dispatch: connection release failed after commit",
                        exc_info=True)
        rows = committed_rows

    for row in rows:
        op_id = row["id"]
        async with _active_lock:
            # The claim query may return after shutdown has taken its snapshot.
            # Do not start a new health wrapper in that closing process.
            if _shutting_down and row["op_type"] == "check_accounts_health":
                continue
            _active_op_ids.add(op_id)
        _op_started_mono[int(op_id)] = time.monotonic()
        # Имя задачи — op:<id>: по нему `_fence_lost_ops` находит задачу
        # операции, которую забрал другой исполнитель.
        if row["op_type"] == "check_accounts_health":
            entered = asyncio.Event()
            _op_task = asyncio.create_task(
                _run_health_dispatch(pool, bot, dict(row), entered), name=f"op:{op_id}")
            _active_health_shutdown_claims[_op_task] = (
                (op_id, row["owner_id"], _WORKER_ID, row["dispatch_claimed_at"]), entered,
            )
            _op_task.add_done_callback(_forget_health_shutdown_claim)
        else:
            _op_task = asyncio.create_task(
                _run_op_task_guarded(pool, bot, dict(row)), name=f"op:{op_id}")
        _active_op_tasks.add(_op_task)
        _op_task.add_done_callback(_active_op_tasks.discard)
        # Слот реестра снимается по done, а не только в finally корутины:
        # create_task, отменённый ДО первого шага, не запускает finally, и
        # op_id остаётся в _active_op_ids навсегда — слот параллельности
        # процесса теряется до перезапуска (available_slots = max - len).
        _op_task.add_done_callback(
            lambda _t, _oid=int(op_id): _active_op_ids.discard(_oid))


async def _run_health_dispatch(pool, bot, row, entered: asyncio.Event) -> None:
    entered.set()
    await _run_op_task_guarded(pool, bot, row)


def _forget_health_shutdown_claim(task: asyncio.Task) -> None:
    _active_health_shutdown_claims.pop(task, None)


# ── Таблица исполнителей операций ────────────────────────────────────────────
# Здесь была цепочка из ~70 веток `elif op_type == ...` внутри _run_op_task.
# Она работала, но делала типы операций НЕАДРЕСУЕМЫМИ: нельзя было спросить у
# модуля «кто исполняет этот op_type» и нельзя было проверить, что каждый
# объявленный в OP_REGISTRY тип вообще исполним — эта связь держалась только на
# том, что автор новой операции не забыл дописать ветку. Теперь соответствие
# «тип → исполнитель» это данные: один словарь, который можно перечислить,
# сверить с реестром (tests/test_op_dispatch.py) и разрезать на драйверы.
#
# Контракт исполнителя: async (pool, bot, op_id, owner_id, params) -> dict.
# Функции с другой сигнатурой оборачиваются адаптером ниже — сигнатура остаётся
# единой, а особенность видна на месте, а не в цепочке условий.
#
# Словарь строится ЛЕНИВО и кэшируется: сами _exec_* определены ниже по файлу,
# и словарь-литерал на этом месте упал бы с NameError при импорте модуля.

# Контракт исполнителя из комментария выше, записанный типом: имя OpHandler
# нигде не определено, и аннотация ссылалась в пустоту.
OpHandler = Callable[[asyncpg.Pool, "Bot", int, int, dict], Awaitable[dict]]

_DISPATCH: dict[str, OpHandler] | None = None


async def _dispatch_gift_transfer(pool, bot, op_id, owner_id, params) -> dict:
    """Подарки живут в отдельном модуле и берут укороченную сигнатуру."""
    from services.gift_operation import _exec_gift_transfer

    return await _exec_gift_transfer(pool, op_id, params)


async def _dispatch_farm_create(pool, bot, op_id, owner_id, params) -> dict:
    """Ферма отлёжки живёт в своём модуле: круг по флоту, отметка слота до создания."""
    from services.resource_farm_ops import exec_create

    return await exec_create(pool, bot, op_id, owner_id, params)


async def _dispatch_farm_tend(pool, bot, op_id, owner_id, params) -> dict:
    """Отлёжка фермы: слот поста занимается до отправки (farm_post_log)."""
    from services.resource_farm_ops import exec_tend

    return await exec_tend(pool, bot, op_id, owner_id, params)


async def _dispatch_scheduled_fill(pool, bot, op_id, owner_id, params) -> dict:
    """Отложенные публикации: слот поста занимается до отправки (channel_scheduled_posts)."""
    from services.scheduled_fill import exec_scheduled_fill

    return await exec_scheduled_fill(pool, bot, op_id, owner_id, params)


async def _dispatch_farm_transfer(pool, bot, op_id, owner_id, params) -> dict:
    """Выдача фермы: позиция метится 'transferring' до запроса, повтор сверяет владельца."""
    from services.resource_farm_ops import exec_transfer

    return await exec_transfer(pool, bot, op_id, owner_id, params)


async def _dispatch_instagram_sync(pool, bot, op_id, owner_id, params) -> dict:
    """Официальная история Direct использует своё соединение и checkpoint."""
    from services.instagram_sync import execute_sync

    return await execute_sync(pool, bot, op_id, owner_id, params)


async def _dispatch_instagram_campaign(pool, bot, op_id, owner_id, params) -> dict:
    """Direct использует свой журнал отправок, не Telegram-сессии флота."""
    from services.instagram_campaign import execute_campaign

    return await execute_campaign(pool, bot, op_id, owner_id, params)


async def _dispatch_contacts_sync(pool, bot, op_id, owner_id, params) -> dict:
    """Синхронизация контактов не шлёт сообщений — bot ей не нужен."""
    return await _exec_contacts_sync(pool, op_id, owner_id, params)


async def _dispatch_contacts_push(pool, bot, op_id, owner_id, params) -> dict:
    """Выгрузка хранилища контактов в книгу аккаунта — bot ей не нужен."""
    return await _exec_contacts_push(pool, op_id, owner_id, params)


async def _dispatch_contacts_import(pool, bot, op_id, owner_id, params) -> dict:
    """Импорт базы контактов из файла в хранилище — bot ему не нужен."""
    return await _exec_contacts_import(pool, op_id, owner_id, params)


async def _dispatch_global_presence_group(pool, bot, op_id, owner_id, params) -> dict:
    """asset_type форсируем: кривые params не должны молча создать канал вместо группы."""
    return await _exec_global_presence_channel(
        pool, bot, op_id, owner_id, {**params, "asset_type": "group"}
    )


async def _dispatch_create_channel(pool, bot, op_id, owner_id, params) -> dict:
    """Channel Factory: один канал через аккаунт. params: {title, about, account_id}."""
    adapted = {**params, "acc_id": params.get("account_id"),
               "prefix": params.get("title"), "count": 1, "is_group": False}
    return await _exec_bulk_create_channels(pool, bot, op_id, owner_id, adapted)


async def _dispatch_create_group(pool, bot, op_id, owner_id, params) -> dict:
    """Group Factory: одна группа через аккаунт. params: {title, account_id, is_supergroup}.

    Операции этого типа больше НИКТО не создаёт: 22.10.2026 снят последний
    отправитель — ручка /api/miniapp/group_factory/submit, у которой не было
    двери (экран-дубль фабрики групп не значился в каталоге, а каталог — это
    и есть боковое меню). Группы создаёт единая фабрика каналов галочкой
    «Создавать группы», тем же `_exec_bulk_create_channels` и с SEO-именами,
    первым постом и автопосевом. Диспетчер оставлен ради строк, которые уже
    лежат в очереди: убрать его — значит уронить операцию, запущенную до
    обновления. Новых не появится, так что удалять его можно, когда в
    operations не останется create_group.
    """
    adapted = {**params, "acc_id": params.get("account_id"),
               "prefix": params.get("title"), "count": 1, "is_group": True}
    return await _exec_bulk_create_channels(pool, bot, op_id, owner_id, adapted)


def _build_dispatch() -> dict:
    """Собрать таблицу «op_type → исполнитель». Вызывается один раз, лениво."""
    return {
        # ── Массовые операции по каналам и ботам ──────────────────────────────
        "mass_publish": _exec_mass_publish,
        "bulk_bot_edit": _exec_bulk_bot_edit,
        "bulk_bot_profile": _exec_bulk_bot_profile,
        "bulk_bot_profile_rollback": _exec_bulk_bot_profile_rollback,
        "bulk_join": _exec_bulk_join,
        "bulk_leave": _exec_bulk_leave,
        "find_contact": _exec_find_contact,
        "bulk_create_channels": _exec_bulk_create_channels,
        "check_channel_rankings": _exec_check_channel_rankings,
        "bot_factory": _exec_bot_factory,
        "bulk_edit_channels": _exec_bulk_edit_channels,
        "bulk_seo_apply": _exec_bulk_seo_apply,
        "bulk_post_to_channel": _exec_bulk_post_to_channel,
        "bulk_chan_exec": _exec_bulk_chan_exec,
        "bulk_post_chans": _exec_bulk_post_chans,
        "pin_last_post": _exec_pin_last_post,
        "channel_import_all": _exec_channel_import_all,
        "channel_add": _exec_channel_add,
        "reclassify_channels": _exec_reclassify_channels,
        "promote_all_admins": _exec_promote_all_admins,
        "crosspost_run": _exec_crosspost_run,
        # ── Global Presence ───────────────────────────────────────────────────
        # Пакет = сначала каналы; бот создаётся отдельной операцией по плану.
        "global_presence_channel": _exec_global_presence_channel,
        "global_presence_package": _exec_global_presence_channel,
        "global_presence_full_package": _exec_global_presence_channel,
        "global_presence_group": _dispatch_global_presence_group,
        "global_presence_bot": _exec_global_presence_bot,
        "gp_bulk_apply": _exec_gp_bulk_apply,
        "seed_presence_pack": _exec_seed_presence_pack,
        "promote_presence_pack": _exec_promote_presence_pack,
        "deploy_network": _exec_deploy_network,
        # ── Группы и сообщества ───────────────────────────────────────────────
        "group_import_all": _exec_group_import_all,
        "group_announce": _exec_group_announce,
        "community_add_channel": _exec_community_add_channel,
        "community_liven": _exec_community_liven,
        "community_create_group": _exec_community_create_group,
        "community_deploy": _exec_community_deploy,
        "community_publish": _exec_community_publish,
        "community_club_invites": _exec_community_club_invites,
        "community_set_staff": _exec_community_set_staff,
        # ── Аккаунты ──────────────────────────────────────────────────────────
        "bulk_update_profile": _exec_bulk_update_profile,
        "check_accounts_health": _exec_check_accounts_health,
        "check_owned_restrictions": _exec_check_owned_restrictions,
        "check_bot_geoban": _exec_check_bot_geoban,
        "scan_owned_resources": _exec_scan_owned_resources,
        "scan_owned_bots": _exec_scan_owned_bots,
        "connect_discovered_bots": _exec_connect_discovered_bots,
        "enable_bot_to_bot": _exec_enable_bot_to_bot,
        "enable_bot_settings_b2b": _exec_enable_bot_settings_b2b,
        "account_warmup": _exec_account_warmup,
        "auto_register": _exec_auto_register,
        "leave_all_chats": _exec_leave_all_chats,
        "read_all_dialogs": _exec_read_all_dialogs,
        "delete_private_dialogs": _exec_delete_private_dialogs,
        "delete_contacts": _exec_delete_contacts,
        "reg_check": _exec_reg_check,
        "entity_analysis": _exec_entity_analysis,
        "phone_check": _exec_phone_check,
        "osint_search": _exec_osint_search,
        # bulk_set_profile — единственная реализация; profile_setter её псевдоним.
        "bulk_set_profile": _exec_bulk_set_profile,
        "profile_setter": _exec_bulk_set_profile,
        # ── Рассылки и охват ──────────────────────────────────────────────────
        "instagram_sync": _dispatch_instagram_sync,
        "instagram_campaign": _dispatch_instagram_campaign,
        "dm_campaign": _exec_dm_campaign,
        "network_broadcast": _exec_network_broadcast,
        "bulk_dm_adhoc": _exec_bulk_dm_adhoc,
        "run_broadcast": _exec_run_broadcast,
        "mass_invite": _exec_mass_invite,
        "create_chatlist_folder": _exec_create_chatlist_folder,
        "self_promo_blast": _exec_self_promo_blast,
        # ── Накрутка ──────────────────────────────────────────────────────────
        "boost_views": _exec_boost_views,
        "boost_reactions": _exec_boost_reactions,
        "boost_stories": _exec_boost_stories,
        "boost_subscribers": _exec_boost_subscribers,
        "boost_bot_starts": _exec_boost_bot_starts,
        # ── Контент и ИИ ──────────────────────────────────────────────────────
        "ai_comment": _exec_ai_comment,
        "content_clone": _exec_content_clone,
        "clone_adapt": _exec_clone_adapt,
        "clone_adapt_rollback": _exec_bulk_bot_profile_rollback,
        "niche_growth_post": _exec_niche_growth_post,
        "niche_scan": _exec_niche_scan,
        "niche_presence": _exec_niche_presence,
        # quick_post переиспользует mass_publish: тот уже умеет явный channel_ids.
        "quick_post": _exec_mass_publish,
        # ── Разведка, жалобы, подарки ─────────────────────────────────────────
        "strike": _exec_strike,
        "mass_report": _exec_mass_report,
        "report_peer": _exec_report_peer,
        "compliance_scan": _exec_compliance_scan,
        "ad_intel_scan": _exec_ad_intel_scan,
        "parse_audience": _exec_parse_audience,
        "gift_scan": _exec_gift_scan,
        "gift_transfer": _dispatch_gift_transfer,
        # ── Ферма отлёжки ─────────────────────────────────────────────────────
        "farm_create": _dispatch_farm_create,
        "farm_tend": _dispatch_farm_tend,
        "farm_transfer": _dispatch_farm_transfer,
        "scheduled_fill": _dispatch_scheduled_fill,
        # ── Прочее ────────────────────────────────────────────────────────────
        "contacts_sync": _dispatch_contacts_sync,
        "contacts_push": _dispatch_contacts_push,
        "contacts_import": _dispatch_contacts_import,
        "create_channel": _dispatch_create_channel,
        "create_group": _dispatch_create_group,
    }


def dispatch_table() -> dict:
    """Таблица «op_type → исполнитель» (ленивая сборка, кэш на модуль)."""
    global _DISPATCH
    if _DISPATCH is None:
        _DISPATCH = _build_dispatch()
    return _DISPATCH


def handler_for(op_type: str):
    """Исполнитель для типа операции или None, если тип неизвестен воркеру."""
    return dispatch_table().get(op_type)


async def _notify_recurring_stopped(
    pool: asyncpg.Pool, bot: Bot, owner_id: int, op_id: int, op_type: str, why: str
) -> None:
    """Сказать владельцу, что повторяющаяся операция больше не продлевается.

    Расписание, оборвавшееся молча, — худший вид отказа: канал просто перестаёт
    наполняться, и владелец узнаёт об этом через неделю, если заметит вообще.
    Best-effort: уведомление не должно ронять завершение операции.
    """
    try:
        await db.notify_if_enabled(
            pool, bot, owner_id, "op_complete",
            f"⏹ <b>Повтор операции #{op_id}</b> (<code>{op_type}</code>) остановлен: {why}.\n\n"
            f"Следующий запуск по расписанию не поставлен. "
            f"Запустите операцию заново, когда ограничение снимется.",
            dedup_key=f"recurring-stop:{op_id}",
            reply_markup=_operation_notice_markup(op_id),
            link=_operation_notice_link(op_id),
        )
    except Exception:
        log_exc_swallow(log, f"op_worker: уведомление об остановке расписания op#{op_id}")


async def _reschedule_recurring(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, op_type: str,
    params: dict, *, productive: bool, why: str = "", stop_reason: str = "",
) -> None:
    """Поставить следующий круг повторяющейся операции — и не оборвать расписание молча.

    ЧТО ЛОМАЛОСЬ. Продление стояло под условием «прогон был продуктивным», и
    один-единственный неудачный круг убивал расписание НАВСЕГДА. Автопостинг,
    заведённый на месяц, умирал от любой случайности: сеть моргнула, весь флот
    на полчаса ушёл в карантин, Telegram ответил ошибкой на все цели сразу.
    Операция честно помечалась 'failed' — и следующий круг просто не ставился.

    Хуже всего, что владелец об этом не узнавал. Про две другие причины обрыва
    (предохранитель, тариф) ему говорят отдельным сообщением; про «круг не
    удался» не говорили ничего, и отказ выглядел так: канал перестал
    наполняться, а через неделю владелец случайно это замечает. Ровно тот же
    разрыв уже закрывали для 'partial' — один сбойный канал в серии не должен
    обрывать серию; для 'failed' остановились на полпути.

    ЧТО ТЕПЕРЬ. Неудачный круг расписание переживает: следующий ставится как
    обычно. Бесконечно это длиться не может — считаем неудачи ПОДРЯД, и на
    _RECURRING_MAX_FAIL_STREAK расписание останавливается с объяснением.
    Успешный круг обнуляет счётчик.

    Почему это безопасно для флота: следующий круг ставится через шину, то есть
    проходит и предохранитель Ban Weather, и гейт тарифа. Если тип операции
    прямо сейчас выжигает аккаунты, круг не встанет — шина не пустит, и
    владелец получит объяснение. Повтор после провала не обходит ни одну защиту,
    он лишь перестаёт быть смертельным для расписания.

    repeat_count на неудачном круге НЕ тратится: «опубликовать 5 раз» означает
    пять публикаций, а не пять попыток. Бесконечности это не создаёт — серию
    неудач ограничивает счётчик подряд.

    Отмена владельцем сюда не приходит: её вызывающий отсекает до вызова.
    Best-effort: не бросает, завершение операции от продления не зависит.
    """
    if op_type not in _RECURRING_OK_OPS:
        return
    try:
        _rmin = int(params.get("repeat_interval_min") or 0)
    except (TypeError, ValueError):
        _rmin = 0
    if _rmin <= 0:
        return
    if stop_reason:
        await _notify_recurring_stopped(pool, bot, owner_id, op_id, op_type, stop_reason)
        return

    try:
        streak = int(params.get(_RECURRING_STREAK_KEY) or 0)
    except (TypeError, ValueError):
        streak = 0
    streak = 0 if productive else streak + 1

    if streak >= _RECURRING_MAX_FAIL_STREAK:
        log.warning(
            "autopost v2: op=%d — %d неудачных кругов подряд, расписание остановлено",
            op_id, streak,
        )
        await _notify_recurring_stopped(
            pool, bot, owner_id, op_id, op_type,
            f"{streak} неудачных запуска подряд"
            + (f" ({why})" if why else ""),
        )
        return

    _next_params = dict(params)
    # Ссылка на журнал ДРУГОЙ операции в новый круг не переносится. Круг — это
    # новая работа: увидев журнал предка, `completed_targets` считает уже
    # опубликованные каналы сделанными и пропускает их, и канал, однажды
    # получивший пост, не получал бы больше НИ ОДНОГО — дырка в наполнении
    # держалась бы вечно, а операция отчитывалась бы об успехе.
    _next_params.pop("retry_of_op", None)
    if streak:
        _next_params[_RECURRING_STREAK_KEY] = streak
    else:
        _next_params.pop(_RECURRING_STREAK_KEY, None)

    if productive:
        _rcount = params.get("repeat_count")
        if _rcount is not None:
            try:
                _rc = int(_rcount) - 1
            except (TypeError, ValueError):
                _rc = 0
            _next_params["repeat_count"] = _rc
            if _rc <= 0:
                return

    # Следующий круг ставится ЧЕРЕЗ ШИНУ, а не прямым INSERT. Прямая запись
    # обходила предохранитель Ban Weather: если этот тип операции прямо сейчас
    # массово убивает аккаунты владельца, расписание всё равно заводило новый
    # круг — расписание оказывалось сильнее защиты, ради которой предохранитель
    # и существует. Обходился и гейт тарифа: автопостинг, заведённый на платном
    # плане, продолжал работать вечно после отмены подписки.
    from services import operation_bus as _obus_r
    import datetime as _dt_r

    _row = await _safe_fetchrow(
        pool, "SELECT label, total_items, created_at FROM operation_queue WHERE id=$1",
        op_id, log_ctx=f"[recurring_label op={op_id}]")
    if op_type in ("mass_publish", "quick_post", "bulk_post_chans"):
        catalog_since = _next_params.get("_publication_catalog_since")
        project_since = _next_params.get("_project_scope_since")
        if not catalog_since:
            created_at = _row.get("created_at") if _row else None
            if not project_since and created_at is None:
                await _notify_recurring_stopped(
                    pool, bot, owner_id, op_id, op_type,
                    "не удалось прочитать время исходного подтверждения публикации",
                )
                return
            catalog_since = project_since or created_at.isoformat()
            _next_params["_publication_catalog_since"] = catalog_since
        if params.get("project_id") is not None and op_type in ("mass_publish", "quick_post"):
            _next_params["_project_scope_since"] = project_since or catalog_since
    _base_label = (_row["label"] if _row else None) or op_type
    # Метку повтора ставим один раз: без этой проверки она копилась кругами
    # («Пост ↻↻↻↻») и к сотому запуску вытесняла из очереди само название.
    _next_label = _base_label if _base_label.endswith(" ↻") else _base_label + " ↻"
    try:
        _next_id = await _obus_r.submit(
            pool, owner_id, op_type, _next_params,
            total_items=(_row["total_items"] if _row else 0),
            scheduled_for=_dt_r.datetime.now(_dt_r.timezone.utc)
            + _dt_r.timedelta(minutes=_rmin),
            label=_next_label,
        )
        log.info(
            "autopost v2: op=%d → следующий круг op=%d через %d мин (неудач подряд: %d)",
            op_id, _next_id, _rmin, streak,
        )
        # ОТМЕТКА «ЦЕПОЧКА ПРОДОЛЖЕНА» на закрываемом круге. Нужна не для
        # красоты: продление идёт ПОСЛЕ записи терминального статуса, и
        # процесс, умерший в этом зазоре (деплой Railway приходит когда
        # угодно), оставлял расписание мёртвым НАВСЕГДА — следующий круг не
        # поставлен, а закрытую операцию больше никто не смотрит. Владелец
        # узнавал об этом по тишине в канале через неделю. По отсутствию
        # отметки сторож `_watchdog_recurring_chain` такую цепочку находит и
        # продолжает.
        await _safe_execute(
            pool,
            "UPDATE operation_queue "
            "   SET params = jsonb_set(COALESCE(params, '{}'::jsonb), "
            "                          '{recurring_next_op}', to_jsonb($2::bigint)) "
            " WHERE id = $1",
            op_id, int(_next_id),
            log_ctx=f"[recurring_mark op={op_id}]")
    except _obus_r.ImmunityBlockedError as _ie:
        # Не сбой: предохранитель намеренно не пускает этот тип операции. Круг
        # пропущен, расписание оборвано — владелец должен узнать об этом, а не
        # по тишине в канале.
        log.warning(
            "autopost v2: op=%d — следующий круг НЕ поставлен, предохранитель: %s",
            op_id, _ie,
        )
        await _notify_recurring_stopped(
            pool, bot, owner_id, op_id, op_type,
            f"предохранитель приостановил этот тип операций: {_ie}")
    except _obus_r.PlanRequiredError as _pe:
        log.warning(
            "autopost v2: op=%d — следующий круг НЕ поставлен, тариф: %s", op_id, _pe)
        await _notify_recurring_stopped(
            pool, bot, owner_id, op_id, op_type,
            "у подписки больше нет доступа к этому типу операций")
    except Exception as _e:
        # Не только лог. У двух именованных отказов выше владелец узнаёт, что
        # расписание оборвалось, а у всех остальных причин оно обрывалось МОЛЧА:
        # канал просто перестаёт наполняться, и владелец замечает это через
        # неделю, если замечает вообще. Это ровно тот худший вид отказа, про
        # который написан _notify_recurring_stopped — и он тут не вызывался.
        log.warning("autopost v2: reschedule failed op=%d: %s", op_id, _e)
        _reliability_metric("infragram_recurring_reschedule_failures_total",
                            op_type=op_type)
        await _notify_recurring_stopped(
            pool, bot, owner_id, op_id, op_type,
            "следующий запуск не удалось поставить из-за технической ошибки")


class _OpOverCeiling(Exception):
    """Операция ЗДОРОВА (двигалась), но не уложилась в потолок прогона.

    Это не зависание и не провал: массовой рассылке положено идти часами
    (пейсинг против банов), и 2–3 тысячи целей на безопасном темпе физически не
    укладываются в шесть часов. Сторож застоя (90 мин без движения) сработал бы
    РАНЬШЕ потолка, если бы операция встала; значит, дойдя до потолка с
    ненулевым прогрессом, она здорова. Такую операцию не валим, а возвращаем в
    очередь — она продолжится с того же места (взятые цели сохранены в журнале).
    """


class _OpStalled(asyncio.TimeoutError):
    """Операция ВСТАЛА: сделала часть работы и перестала двигаться.

    Наследник TimeoutError, чтобы все, кто уже ловит таймаут, ловили и его;
    но несёт `where` — человеческое описание места, где встала (последняя
    цель журнала и сколько сделано). Раньше владелец получал одну и ту же
    фразу «либо не уложилась, либо перестала двигаться» и не мог понять ни
    что случилось, ни на какой цели.
    """

    def __init__(self, where: str = "", stalled_min: int = 0):
        super().__init__(where)
        self.where = where
        self.stalled_min = stalled_min


async def _describe_stall(pool, op_id: int, done: int, stalled_min: int) -> str:
    """Где встала операция: последняя цель журнала, её исход и прогресс.

    Только читает: решение о прерывании ещё может измениться, пока идёт запрос.
    Описание — помощь человеку, а не условие прерывания.
    """
    total = 0
    last = None
    try:
        row = await _safe_fetchrow(
            pool, "SELECT total_items FROM operation_queue WHERE id=$1", op_id,
            log_ctx=f"[stall_where op={op_id}]")
        total = int(row["total_items"] or 0) if row else 0
        last = await _safe_fetchrow(
            pool,
            "SELECT target, status FROM operation_log WHERE op_id=$1 "
            "AND lower(COALESCE(status, '')) <> 'info' "
            + _obus_reg.REAL_TARGET_SQL +
            "ORDER BY id DESC LIMIT 1", op_id,
            log_ctx=f"[stall_where op={op_id}]")
    except Exception:
        log_exc_swallow(log, f"op_worker: описание застоя op={op_id}")
    _st_ru = {"ok": "успешно", "error": "ошибка", "fail": "ошибка",
              "failed": "ошибка", "skip": "пропущена", "skipped": "пропущена",
              "started": "запрос отправлен, ответа нет"}
    parts = [f"Нет движения {stalled_min} мин"]
    parts.append(f"сделано {done} из {total}" if total else f"сделано {done}")
    if last and last["target"]:
        _s = str(last["status"] or "").lower()
        parts.append(f"последняя цель — {str(last['target'])[:64]}"
                     + (f" ({_st_ru.get(_s, _s)})" if _s else ""))
    return "; ".join(parts)


async def _record_stall(pool, op_id: int, done: int, where: str) -> None:
    """Record the stall after the watcher has made its decision."""
    await _journal_write(
        pool,
        "INSERT INTO operation_log(op_id, step_num, target, status, message) "
        "VALUES($1, $2, $3, 'info', $4)",
        op_id, int(done), "Операция встала",
        (where + ". Прогон прерван, аккаунты освобождены; повтор продолжит "
         "со следующей цели.")[:200],
        log_ctx=f"[stall_where op={op_id}]", where="stall_guard")


_op_awaiting_child_cleanup: set[asyncio.Task] = set()


async def _run_with_stall_guard(pool: asyncpg.Pool, coro, op_id: int, op_type: str,
                                timeout_s: float):
    """Выполнить исполнителя с ДВУМЯ ограничениями: потолок времени и застой.

    Потолок (`timeout_s`) отвечает «не слишком ли долго», сторож застоя —
    «двигается ли вообще». Второй вопрос важнее: операция, повисшая на ответе
    Telegram, до сих пор держала слот и арендованные аккаунты до самого потолка,
    то есть часами после того, как перестала работать.

    Застой считается по `done_items` — счётчику, который исполнители и так
    двигают после каждой взятой цели. Сторож срабатывает, только если операция
    УЖЕ что-то сделала: длинная подготовка (разбор большой аудитории до первой
    цели) не должна выглядеть застоем. Поэтому он строго добавляет защиту и
    ничего не отнимает — раньше такая операция всё равно дошла бы до потолка.

    Бросает asyncio.TimeoutError, как `asyncio.wait_for`: вызывающий уже умеет
    превращать это в понятный владельцу текст и обычный повтор.
    """
    task = asyncio.ensure_future(coro)
    deadline = time.monotonic() + float(timeout_s)
    last_done = -1
    last_move = time.monotonic()
    stall_s = _OP_STALL_MIN * 60
    stop_delivered = False

    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                # Потолок прогона. Здоровую длинную операцию (двигалась в
                # пределах окна застоя) не валим — её продолжит повтор. Если же
                # к потолку операция подошла без прогресса (done==0: не взяла ни
                # одной цели за все часы — скорее всего, повисла на подготовке),
                # это настоящее зависание: обычный таймаут и честный повтор.
                # Исключение: прогон СЕЙЧАС в объявленной паузе (тихие часы DM,
                # флуд) — это осознанное ожидание, а не зависание. Такую операцию
                # продолжаем штатно, даже если до паузы она не успела ни цели
                # (ночная рассылка легально ждёт утра). Иначе любая рассылка,
                # упёршаяся в потолок во время ночи аккаунтов, падала «Ошибкой».
                _in_declared_pause = _declared_pause_until.get(int(op_id), 0.0) > time.monotonic()
                if _in_declared_pause or (last_done > 0 and (time.monotonic() - last_move) < stall_s):
                    raise _OpOverCeiling
                raise asyncio.TimeoutError
            try:
                return await asyncio.wait_for(
                    asyncio.shield(task), timeout=min(_OP_STALL_POLL_S, left))
            except asyncio.TimeoutError:
                pass

            row = await _safe_fetchrow(
                pool, "SELECT done_items FROM operation_queue WHERE id=$1", op_id,
                log_ctx=f"[stall_guard op={op_id}]")
            try:
                done = int((row or {})["done_items"] or 0)
            except (KeyError, TypeError, ValueError, IndexError):
                # Не прочитали счётчик — считаем, что операция движется. Сторож
                # не имеет права убивать работу из-за сбоя собственного зрения.
                last_move = time.monotonic()
                continue

            if done != last_done:
                last_done = done
                last_move = time.monotonic()
                continue

            if _declared_pause_until.get(int(op_id), 0.0) > time.monotonic():
                # Прогон стоит ОСОЗНАННО: пейсинг или назначенная Telegram
                # пауза (`_pause_watching_for_cancel`). Это не застой, а
                # соблюдение правил — снимать за него прогон значит наказывать
                # за осторожность. Зависание ПОСЛЕ паузы сторож поймает: у
                # объявления есть свой дедлайн.
                last_move = time.monotonic()
                continue

            if done > 0 and (time.monotonic() - last_move) >= stall_s:
                stalled_min = int((time.monotonic() - last_move) // 60)
                description = await _describe_stall(pool, op_id, done, stalled_min)
                # Preserve a completed value or original exception, not a false stall.
                if task.done() and not task.cancelled() and time.monotonic() < deadline:
                    return task.result()
                log.error(
                    "op_worker: op_id=%d op_type=%s не двигается %d мин "
                    "(done_items=%d) — прогон прерван, слот и аккаунты "
                    "освобождаются", op_id, op_type, _OP_STALL_MIN, done,
                )
                _reliability_metric("infragram_op_stalls_total", op_type=op_type)
                await _record_stall(pool, op_id, done, description)
                raise _OpStalled(description, stalled_min)
    except asyncio.CancelledError:
        stop_delivered = True
        raise
    finally:
        if not task.done():
            # An independently fenced child can already be in finally.
            # A second CancelledError there can skip its only receipt write.
            if not isinstance(task, asyncio.Task) or not task.cancelling():
                task.cancel()
            # Do not cancel the wrapper's cleanup wait twice through another
            # ownership fence. This is bounded, not proof the transport closed.
            # A first stop must still supersede a natural timeout.
            wrapper = asyncio.current_task() if stop_delivered else None
            if wrapper is not None:
                _op_awaiting_child_cleanup.add(wrapper)
            try:
                await asyncio.wait([task], timeout=30)
            except Exception:
                log_exc_swallow(log, f"op_worker: сворачивание op={op_id}")
            finally:
                if wrapper is not None:
                    _op_awaiting_child_cleanup.discard(wrapper)


async def _park_failed_dispatch_if_held(pool, op_id, owner_id, claimed_at):
    """Apply late owner controls only to the failing attempt; never retry it here."""
    await _retrying_execute(
        pool,
        "UPDATE operation_queue SET "
        "status=CASE WHEN pause_requested THEN 'paused' WHEN requires_approval THEN 'waiting_approval' "
        "ELSE 'pending' END, started_at=NULL, claimed_by=NULL, acct_wait_since=NULL "
        "WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4 AND status='running' "
        "AND (pause_requested OR requires_approval OR scheduled_for>now())",
        op_id, owner_id, _WORKER_ID, claimed_at,
        where="dispatch_error_owner_control", log_ctx=f"[dispatch_error_owner_control op={op_id}]",
    )


def _operation_exception_preview(exc: Exception) -> str:
    """Mask complete known credential patterns before any diagnostic is clipped."""
    try:
        raw = str(exc)
        # A partial scan can cut off the delimiter needed to recognize a secret.
        if len(raw) <= 8192:
            return redact_secrets(raw, limit=len(raw))[:500]
    except Exception:
        # Broken stringification or masking must not prevent a terminal write.
        pass
    return "Подробности ошибки скрыты"


async def _run_op_task_guarded(pool: asyncpg.Pool, bot: Bot, row: dict) -> None:
    """Точка входа поллера: реестр активных операций освобождается ВСЕГДА.

    ПОЧЕМУ ОТДЕЛЬНАЯ ОБЁРТКА. `_run_op_task` снимает op_id с `_active_op_ids` в
    своём `finally` — но этот `finally` живёт ВНУТРИ `async with owner_sem`, то
    есть накрывает не всю функцию. Пролог до семафора (разбор params, чтение
    предохранителя, ожидание самого семафора) остаётся снаружи, и любое
    исключение там оставляет op_id в реестре НАВСЕГДА.

    Цена такой утечки максимальная из возможных. Операция числится активной в
    памяти процесса, а по этому же признаку её ЩАДЯТ оба сторожа зависших и
    алерт о застрявших: операция навечно остаётся в 'running', держит слот
    параллельности владельца и не видна как проблема. Три таких случая — и у
    владельца не стартует вообще ничего, до перезапуска процесса.

    Здесь же разбирается и само исключение: операция, не дошедшая до
    исполнителя, раньше умирала внутри задачи без следа (create_task без
    обработчика прячет ошибку до сборки мусора), а в очереди оставалась
    'running'. Теперь она идёт через обычный повтор, а исчерпав его — в честный
    терминальный статус с причиной.
    """
    op_id = int(row["id"])
    claimed_at = row.get("dispatch_claimed_at")
    owner_id = row.get("owner_id")
    attempt = ((op_id, owner_id, _WORKER_ID, claimed_at)
               if owner_id is not None and claimed_at is not None else None)
    dispatch_token = _current_dispatch_attempt.set(attempt)
    try:
        await _run_op_task(pool, bot, row)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.exception("op_worker: op=%s не дошла до исполнителя: %s", op_id, e)
        claimed_at = row.get("dispatch_claimed_at")
        if claimed_at is None:
            # Only the dispatcher can supply this durable claim identity.
            return
        try:
            requeued = await _maybe_requeue(
                pool, op_id, e, {}, str(row.get("op_type") or ""),
                bot=bot, owner_id=row["owner_id"], dispatch_claimed_at=claimed_at,
            )
            if not requeued:
                # Сбой ДО исполнителя (разбор params, предохранитель, семафор).
                # Внутри одного прогона сделанного здесь нет, но журнал целей
                # переживает возвраты в очередь: операция, уже отработавшая
                # часть целей и вернувшаяся после флуд-паузы, могла упасть в
                # прологе — и закрывалась ровным провалом без единой цифры.
                _pro_op_type = str(row.get("op_type") or "unknown")
                _pro_params = row.get("params")
                if isinstance(_pro_params, str):
                    try:
                        _pro_params = json.loads(_pro_params)
                    except (ValueError, TypeError):
                        _pro_params = None
                if not isinstance(_pro_params, dict):
                    _pro_params = {}
                _pro_ok, _pro_failed = await _journal_counters(pool, op_id)
                _pro_status = op_status.classify_final(
                    op_status.FAILED, ok=_pro_ok, failed=_pro_failed)
                _pro_preview = _operation_exception_preview(e)
                _pro_reason = f"Операция не запустилась: {_pro_preview[:200]}"
                _pro_summary = (
                    f"⚠️ Успело {_pro_ok}, затем операция не смогла запуститься"
                    if _pro_ok else f"❌ {_pro_reason}"
                )
                _pro_closed = await _op_closed_by_us(
                    pool, op_id,
                    "UPDATE operation_queue SET status=$3, finished_at=now(), "
                    "started_at=NULL, error_msg=COALESCE(error_msg, $1), "
                    "result=$4::jsonb, acct_wait_since=NULL "
                    f"WHERE id=$2 AND status NOT IN {op_status.sql_terminal_list()} "
                    "AND status='running' AND owner_id=$5 AND claimed_by=$6 AND started_at=$7 "
                    "AND pause_requested IS NOT TRUE AND requires_approval IS NOT TRUE "
                    "AND (scheduled_for IS NULL OR scheduled_for<=now())",
                    _pro_reason, op_id, _pro_status,
                    json.dumps(
                        _normalize_result(
                            {"status": _pro_status, "ok": _pro_ok,
                             "failed": _pro_failed, "reason": _pro_reason,
                             "summary": _pro_summary},
                            _pro_op_type, 0.0),
                        ensure_ascii=False),
                    row["owner_id"], _WORKER_ID, claimed_at,
                    log_ctx=f"[run_op_prologue_fail op={op_id}]",
                    final_status=_pro_status,
                )
                # Ноль строк — операция уже терминальна (почти всегда отмена
                # владельцем). Об исходе, которого не было, не докладываем;
                # то же и при незаписанном финале (разбор — в общей двери).
                if not _pro_closed:
                    await _park_failed_dispatch_if_held(pool, op_id, row["owner_id"], claimed_at)
                if _pro_closed:
                    await _announce_op_outcome(
                        pool, op_id, row.get("owner_id"), _pro_op_type,
                        _pro_params, _pro_status, _pro_ok, _pro_failed,
                        _pro_summary)
                    from html import escape as _escape_html

                    await _notify_owner_about_op(
                        pool, bot, row.get("owner_id"),
                        f"❌ <b>Операция #{op_id}</b> не запустилась: "
                        f"{_escape_html(_pro_preview[:150], quote=False)}\n\nПопробуйте запустить её снова."
                        + (f"\n\nУже отработанные цели ({_pro_ok}) повтор "
                           f"пропустит." if _pro_ok else ""),
                        dedup_key=f"prologue-fail:{op_id}", op_id=op_id,
                    )
        except Exception:
            log_exc_swallow(log, f"op_worker: разбор сбоя пролога op={op_id}")
    finally:
        _current_dispatch_attempt.reset(dispatch_token)
        async with _active_lock:
            _active_op_ids.discard(op_id)


async def _run_op_task(pool: asyncpg.Pool, bot: Bot, row: dict) -> None:
    """Запустить одну операцию в отдельной asyncio-задаче."""
    op_id = row["id"]
    owner_id = row["owner_id"]
    op_type = row["op_type"]
    # Трассировка (аудит №6): операция бежит в своей asyncio-задаче, поэтому
    # контекст корреляции здесь изолирован. Проставляем его в НАЧАЛЕ — тогда
    # каждая строка лога этой операции несёт cid/op_id/user_id, и разбор аварии
    # («логи запуска как ты просил») перестаёт быть склейкой вручную. Инфра уже
    # была (services.logger), но фоновые операции её не выставляли.
    from services.logger import set_correlation_id, generate_correlation_id
    set_correlation_id(
        correlation_id=generate_correlation_id(),
        user_id=owner_id,
        op_id=f"op{op_id}",
    )
    # Чья это задача — для совместной работы операций на одном аккаунте
    # (захват и освобождение трогают только долю этой операции).
    _current_op.set(int(op_id))
    try:
        from services import shared_sessions as _ss
        _ss._current_owner.set(int(owner_id))
    except Exception:
        pass
    _t_started = time.monotonic()      # метрика длительности операции (аудит №6)
    params = (
        row["params"]
        if isinstance(row["params"], dict)
        else json.loads(row["params"] or "{}")
    )
    from services.operation_secrets import unseal_operation_params

    params = unseal_operation_params(params)

    # Skip operations waiting for user approval
    if row.get("requires_approval") and row.get("status") == "waiting_approval":
        async with _active_lock:
            _active_op_ids.discard(op_id)
        return

    # Circuit breaker: skip if owner is in cooldown
    # ОБЩЕЕ состояние: пауза, поставленная соседней репликой, обязана остановить
    # и нас — иначе предохранитель не предохраняет ничего.
    _cb_now = await circuit_breaker_status(owner_id)
    if _cb_now.get("status") == "open":
        remaining = _cb_now.get("cooldown_remaining_s", 0) or 0
        log.warning(
            "op_worker: circuit breaker OPEN for owner=%d op=%d — pausing %ds",
            owner_id, op_id, remaining,
        )
        # Вернуть операцию в очередь с отложенным повтором, иначе она зависнет
        # в 'running' до stale-watchdog (60 мин) и займёт слот параллельности.
        try:
            await _release_op_for_circuit(pool, op_id, remaining)
        except Exception:
            log_exc_swallow(log, "op_worker: circuit release failed op=%d", op_id)
        await _explain_circuit_pause(pool, bot, owner_id, remaining)
        async with _active_lock:
            _active_op_ids.discard(op_id)
        return

    # Получить семафор для ограничения параллельных операций на одного владельца
    try:
        owner_sem = await _get_owner_semaphore(owner_id)
    except Exception:
        log.exception(
            "op_worker: failed to get semaphore for owner=%d op=%d", owner_id, op_id
        )
        async with _active_lock:
            _active_op_ids.discard(op_id)
        return

    progress_task: asyncio.Task | None = None
    acknowledged_status: str | None = None
    _t_start = time.monotonic()
    log.info(
        "op_worker: starting op_id=%d op_type=%s owner=%d", op_id, op_type, owner_id
    )

    # Захват с потолком, а не бессрочное ожидание: подробности — у
    # _OWNER_SEM_WAIT_S. Не дождались — операция возвращается в очередь, а не
    # стоит в 'running' без прогресса.
    try:
        await asyncio.wait_for(owner_sem.acquire(), timeout=_OWNER_SEM_WAIT_S)
    except asyncio.TimeoutError:
        log.warning(
            "op_worker: место в семафоре владельца %d не освободилось за %dс — "
            "операция %d возвращается в очередь", owner_id, _OWNER_SEM_WAIT_S, op_id)
        _reliability_metric("infragram_op_owner_sem_defers_total", 1)
        try:
            await _release_op_for_owner_limit(pool, op_id)
        except Exception:
            log_exc_swallow(log, f"op_worker: owner_sem release failed op={op_id}")
        async with _active_lock:
            _active_op_ids.discard(op_id)
        return

    async with _releasing(owner_sem):
        try:
            # Уведомить пользователя о приёме операции исполнителем.
            try:
                if (op_type == "check_accounts_health"
                        and _obus_reg.is_ordinary_quick_owner_health(params)):
                    await _notify_operation_accepted(
                        pool, bot, owner_id, op_id, op_type, miniapp_feed_only=True)
                else:
                    await _notify_operation_accepted(
                        pool, bot, owner_id, op_id, op_type,
                        scheduled=isinstance(params, dict) and bool(params.get("scheduled")))
            except Exception:
                log_exc_swallow(log, f"Сбой отправки уведомления о запуске операции #{op_id}")

            _handler = handler_for(op_type)
            own_health_check = (
                _handler is _exec_check_accounts_health
                and not (params.get("cross_owner") and params.get("account_ids"))
            )
            transport_failure = None
            if own_health_check:
                from services import health_transport_settings

                try:
                    await health_transport_settings.prime(pool, owner_id)
                except Exception as exc:
                    log.warning("check_accounts_health: transport unconfirmed op_id=%s (%s)",
                                op_id, type(exc).__name__)
                    if isinstance(exc, health_transport_settings.InvalidHealthTransportSettings):
                        transport_failure = (
                            "Настройки прокси или IPv6 некорректны. Аккаунты не подключались."
                        )
                    else:
                        transport_failure = (
                            "Не удалось подтвердить настройки подключения. Аккаунты не подключались."
                        )
            else:
                # Праймим per-owner политику прокси в кэш account_manager, чтобы
                # массовые исполнители (словари аккаунтов несут owner_id) применяли
                # выбор владельца strict/allow_direct, а не только процессный дефолт.
                try:
                    from services import account_manager as _am
                    _am.set_owner_proxy_policy(owner_id, await db.get_proxy_policy(pool, owner_id))
                    # И IPv6-подсеть — по тем же причинам, но цена ошибки выше.
                    # Кэш подсети заполняется ТОЛЬКО при сохранении настройки, то есть
                    # в процессе, обслужившем запрос мини-аппа. Воркер о ней не знает
                    # и уводит аккаунт НАПРЯМУЮ с host-IP, тогда как одиночные вызовы
                    # (они читают подсеть из БД) идут с IPv6 аккаунта. Одна сессия с
                    # двух адресов — это AUTH_KEY_DUPLICATED, то есть мёртвый аккаунт,
                    # а снаружи «операция ничего не делает».
                    # ..._or_raise: сбой чтения НЕ должен выглядеть как «подсети нет» —
                    # иначе он же и уведёт аккаунт напрямую. Не прочитали — оставляем
                    # кэш как есть.
                    _am.set_owner_ipv6_subnet(
                        owner_id, await db.get_ipv6_subnet_or_raise(pool, owner_id))
                    # И карту транспорта аккаунтов — по той же причине и с той же
                    # ценой ошибки. Массовые исполнители ходят по собственным
                    # выборкам, в которых почти нигде нет cf_relay_url: без карты
                    # аккаунт с релеем уйдёт в операции НАПРЯМУЮ, а одиночные вызовы
                    # (канонический запрос) — через релей. Два адреса на одну
                    # сессию — AUTH_KEY_DUPLICATED.
                    await _am.prime_account_transport(pool, owner_id)
                except Exception:
                    log_exc_swallow(log, f"prime proxy_policy op#{op_id}")

            # Гидрируем flood-state владельца из БД (аудит #5): после рестарта
            # процесса накопленная осторожность по флудам (cooldown/риск) должна
            # восстановиться, а не начинаться с нуля базовым темпом.
            if transport_failure is None:
                try:
                    from services import flood_engine as _fe
                    _acc_ids = [int(r["id"]) for r in (await _safe_fetch(
                        pool, "SELECT id FROM tg_accounts WHERE owner_id=$1", owner_id) or [])]
                    await _fe.hydrate_states(pool, _acc_ids)
                except Exception:
                    log_exc_swallow(log, f"hydrate flood-state op#{op_id}")

            # Only the queue adds the attempt timestamp. Recheck after all
            # potentially slow preparation and before starting any executor.
            if "dispatch_claimed_at" in row and not await _admit_claimed_dispatch(pool, row):
                return

            # Запустить фоновый монитор прогресса для длинных операций.
            # Обслуживающие op-типы (contacts_sync) НЕ мониторим — иначе поминутный
            # спам «0%» по одной и той же операции.
            # Плановая фоновая проверка (params.scheduled) — тоже без прогресса:
            # владелец её не запускал и о ходе знать не должен.
            _scheduled_run = isinstance(params, dict) and bool(params.get("scheduled"))
            if op_type not in _QUIET_PROGRESS_OPS:
                if transport_failure is None and not _scheduled_run:
                    progress_task = asyncio.create_task(
                        _progress_monitor(pool, bot, op_id, owner_id, op_type)
                    )

            # Диспетчеризация по таблице (см. _build_dispatch выше): раньше здесь
            # стояла цепочка из ~70 `elif op_type == ...`.
            project_claimed_at = row.get("dispatch_claimed_at") if op_type == "deploy_network" else None
            # Only the built-in health executor accepts this private claim.
            # Dynamic registry handlers do not receive extra kwargs.
            health_claimed_at = (row.get("dispatch_claimed_at")
                                 if _handler is _exec_check_accounts_health else None)
            catalogue_claimed_at = (row.get("dispatch_claimed_at")
                                    if _handler is _exec_reclassify_channels else None)
            outcome_claimed_at = project_claimed_at or health_claimed_at or catalogue_claimed_at
            if transport_failure is not None:
                result = {"status": "failed", "reason": transport_failure,
                          "summary": transport_failure, "checked": 0}
            elif _handler is None:
                log.warning(
                    "op_worker: unknown op_type=%r for op_id=%s owner_id=%s — marking failed",
                    op_type,
                    op_id,
                    owner_id,
                )
                result = {
                    "status": "failed",
                    "reason": f"unknown op_type: {op_type}",
                    "summary": f"⚠️ Неизвестный тип операции: {op_type}",
                }
            else:
                # Локальный импорт — как и остальные обращения к шине в этом
                # файле (operation_bus тянет подписки и иммунитет, модульный
                # импорт замкнул бы цикл).
                from services import operation_bus as _obus_t

                _timeout_s = _obus_t.timeout_for(op_type, _OP_TIMEOUT_DEFAULT_S)
                execution = {"claimed_at": outcome_claimed_at} if outcome_claimed_at is not None else {}
                try:
                    result = await _run_with_stall_guard(
                        pool,
                        _handler(pool, bot, op_id, owner_id, params, **execution),
                        op_id, op_type, _timeout_s,
                    )
                except _ProjectAttemptStopped:
                    # The cancelled or replacement attempt owns the row now.
                    # This worker must not publish a terminal result for it.
                    return
                except asyncio.TimeoutError as _to:
                    # Громко: зависшая операция раньше не оставляла следа вообще.
                    log.error(
                        "op_worker: op_id=%d op_type=%s превысила потолок %dс — "
                        "прогон прерван, аккаунты и слот освобождаются",
                        op_id, op_type, _timeout_s,
                    )
                    _reliability_metric(
                        "infragram_op_timeouts_total", op_type=op_type)
                    if isinstance(_to, _OpStalled):
                        import html as _html_st
                        # Встала посреди работы — говорим ГДЕ, и сразу:
                        # короткий повтор не доходит до уведомлений
                        # _maybe_requeue, и владелец видел «Выполняется» без
                        # движения, не зная, что операция перезапускается.
                        await _notify_owner_about_op(
                            pool, bot, owner_id,
                            f"⚠️ <b>Операция #{op_id}</b> встала: "
                            f"{_html_st.escape(_to.where)}.\n\nПрогон прерван, "
                            f"аккаунты освобождены. Если остались попытки, "
                            f"операция перезапустится сама и продолжит со "
                            f"следующей цели — сделанное не повторится.",
                            dedup_key=f"stall:{op_id}:{_to.where[:40]}",
                            op_id=op_id)
                        raise TimeoutError(
                            f"Операция встала и прервана: {_to.where}. "
                            f"Прогон прерван, "
                            f"взятые цели сохранены — повтор продолжит с того "
                            f"же места."
                        ) from _to
                    raise TimeoutError(
                        f"Операция была прервана: она либо не уложилась в "
                        f"{_timeout_s // 60} мин, либо перестала двигаться дольше "
                        f"{_OP_STALL_MIN} мин (вероятно, зависла на ответе "
                        f"Telegram или прокси). Взятые цели сохранены — повтор "
                        f"продолжит с того же места."
                    ) from _to
                except _OpOverCeiling:
                    # Здоровая длинная операция (двигалась вплоть до потолка).
                    # Не провал: возвращаем в очередь, продолжит с того же места.
                    # Исключение — операция, живущая от создания дольше
                    # абсолютного предела (защита в глубину): её проваливаем
                    # обычным путём, как зависшую.
                    _crow = await _safe_fetchrow(
                        pool,
                        "SELECT done_items, total_items, "
                        "EXTRACT(EPOCH FROM (now() - created_at)) AS age_s "
                        "FROM operation_queue WHERE id=$1",
                        op_id, log_ctx=f"[ceiling op={op_id}]")
                    _crow = dict(_crow) if _crow else {}
                    try:
                        _cdone = int(_crow.get("done_items") or 0)
                        _ctotal = int(_crow.get("total_items") or 0)
                    except (TypeError, ValueError):
                        _cdone = _ctotal = 0
                    try:
                        _age_s = float(_crow.get("age_s") or 0.0)
                    except (TypeError, ValueError):
                        _age_s = 0.0
                    if _age_s <= _OP_CEILING_MAX_LIFETIME_S:
                        log.warning(
                            "op_worker: op_id=%d op_type=%s достигла потолка %dс на "
                            "здоровом прогрессе (%d/%d) — не провал, продолжит повтором",
                            op_id, op_type, _timeout_s, _cdone, _ctotal,
                        )
                        await _resume_op_over_ceiling(
                            pool, op_id, bot=bot, owner_id=owner_id,
                            done_so_far=_cdone, total_items=_ctotal)
                        return
                    log.error(
                        "op_worker: op_id=%d op_type=%s живёт %.0fс (> предела %dс) — "
                        "прекращаем продолжения, проваливаем как застрявшую",
                        op_id, op_type, _age_s, _OP_CEILING_MAX_LIFETIME_S,
                    )
                    _reliability_metric(
                        "infragram_op_timeouts_total", op_type=op_type)
                    raise TimeoutError(
                        "Операция шла дольше предельного срока и остановлена. "
                        "Взятые цели сохранены — запустите заново, продолжит с "
                        "того же места."
                    )

            _local_project_receipt = type(result) is _LocallyRestoredProjectResult
            if _local_project_receipt:
                result = dict(result)
            project_state = None
            current_attempt = None
            if outcome_claimed_at is not None:
                # A late reply cannot finish, retry or announce a successor.
                # For a project a reply can still prove a resource exists.
                owned_columns = "status, done_items, total_items" if _local_project_receipt else "status"
                current_attempt = await _retrying_fetchrow(
                    pool,
                    f"SELECT {owned_columns} FROM operation_queue WHERE id=$1 AND owner_id=$2 "
                    "AND claimed_by=$3 AND started_at=$4 AND status IN ('running','cancelled')",
                    op_id,owner_id,_WORKER_ID,outcome_claimed_at,
                    log_ctx=f"[owned_outcome_attempt op={op_id}]",
                )
                if not current_attempt:
                    return
                project_state = current_attempt["status"]

            if (project_claimed_at is not None and project_state == "running"
                    and result.get("project_local_repair") is True):
                await _recover_claimed_dispatch(
                    pool, op_id, owner_id, project_claimed_at,
                    where="project_local_repair",
                    last_error="Ответ Telegram сохранён; повторится только запись в каталог",
                )
                return

            # Флот временно занят другими операциями — не проваливаем, а мягко
            # возвращаем в очередь (запустится, когда освободятся аккаунты).
            if result.get("status") == "requeue":
              if project_state != "cancelled":
                # defer_s задаётся, когда задержку назначил не дефицит флота, а
                # внешнее ограничение (флуд-пауза Telegram). У таких возвратов
                # свой путь: _requeue_op_no_accounts проваливает операцию, если
                # та ждёт дольше _ACCT_WAIT_MAX_MIN от создания, а ждать час,
                # который назначил Telegram, — штатное поведение, а не сбой.
                _defer_s = result.get("defer_s")
                if _defer_s:
                    await _defer_op_for_flood(
                        pool, op_id, int(_defer_s), result.get("reason") or "",
                        bot=bot, owner_id=owner_id,
                        cause=str(result.get("defer_cause") or "flood"))
                else:
                    await _requeue_op_no_accounts(
                        pool, op_id, bot=bot, owner_id=owner_id,
                        # Слова исполнителя о помехе: по истечении предела их
                        # сообщают владельцу вместо выдуманной причины.
                        reason=(str(result.get("reason") or "").strip()
                                or str(result.get("summary") or "").strip()),
                        factory_wait=result.get("factory_wait"), factory_claimed_at=row.get("dispatch_claimed_at"),
                        **({"health_wait_claimed_at": health_claimed_at} if health_claimed_at is not None else {}),
                        **({"factory_unconfirmed": True}
                           if op_type == "bulk_create_channels" and result.get("factory_unconfirmed") is True
                           else {}))
                return

            # Отмена — такой же терминальный статус, как done/partial/failed, и
            # закрывается так же полно: см. _finish_cancelled_op. Статус мог
            # поставить и сам исполнитель (вернул 'cancelled'), и владелец
            # кнопкой (в очереди уже 'cancelled') — оба случая один путь.
            _said_cancelled = (project_state == "cancelled" if project_state is not None
                              else result.get("status") == "cancelled")
            if not _said_cancelled and project_state is None:
                current = await _retrying_fetchrow(
                    pool,
                    "SELECT status FROM operation_queue WHERE id=$1",
                    op_id,
                    log_ctx=f"[run_op_check_cancel op={op_id}]",
                )
                _said_cancelled = bool(current and current["status"] == "cancelled")
            if _said_cancelled:
                await _finish_cancelled_op(
                    pool, op_id, owner_id, op_type, params, result,
                    round(time.monotonic() - _t_start, 1),
                    **({"project_claimed_at": outcome_claimed_at} if outcome_claimed_at is not None else {}))
                return

            # Исполнитель уже вышел сам; ждать текущую task здесь нельзя.
            # Общая дверь применяет последний intent владельца через CAS.
            if result.get("status") == "paused":
                await _settle_owner_interrupt(pool, op_id, None, "pause", owner_id=owner_id)
                return

            elapsed = time.monotonic() - _t_start
            duration_seconds = round(elapsed, 1)
            _restored_locally = (
                op_type == "deploy_network"
                and project_claimed_at is not None
                and project_state == "running"
                and _local_project_receipt
            )
            result = _normalize_result(result, op_type, duration_seconds)
            # Явно выбранные аккаунты, которые операция просила, но не получила
            # (заняты, на кулдауне, в карантине). Раньше они выпадали молча, и
            # итог «✅ 3/3» на выборе из десяти читался как полная работа.
            _short = await _claim_shortfall_note(pool, owner_id, op_id, params)
            if _short and "Не пошли в работу" not in str(result.get("summary") or ""):
                result["summary"] = (
                    (str(result.get("summary") or "").rstrip() + "\n" + _short).strip())
                if op_status.normalize(result.get("status")) not in (
                        op_status.FAILED, op_status.PARTIAL):
                    result["status"] = op_status.PARTIAL
            # Честный финальный статус — решает services/op_status.classify_final
            # по РЕАЛЬНЫМ счётчикам, а не по слову исполнителя.
            #
            # История класса. Сначала success-путь жёстко писал 'done', из-за
            # чего операция выглядела выполненной, даже когда исполнитель вернул
            # status='failed' или когда все элементы провалились. Это чинилось
            # здесь же ветвлением done/failed — и осталась вторая половина той же
            # лжи: операция, взявшая 203 цели из 380 со 177 ошибками, попадала в
            # ветку 'done' и уходила владельцу с зелёной галочкой. Недоведённая
            # работа теперь имеет собственный терминальный статус 'partial'.
            _ok = int(result.get("ok", 0) or 0)
            _failed = int(result.get("failed", 0) or 0)
            # Local receipt restoration has finished all writes and has no
            # in-flight Telegram task. Reuse the already-fenced complete
            # snapshot; all other paths take the original fresh progress read.
            # The terminal write below still checks the claim and cancellation.
            _snapshot_total = current_attempt["total_items"] if _restored_locally else None
            if (_restored_locally and not _short and _snapshot_total is not None
                    and _snapshot_total > 0 and _snapshot_total == current_attempt["done_items"]):
                _progress = current_attempt
            else:
                _progress = await _safe_fetchrow(
                    pool,
                    "SELECT done_items, total_items FROM operation_queue WHERE id=$1",
                    op_id,
                    log_ctx=f"[run_op_progress op={op_id}]",
                )
            # Прогресс берём не только из очереди: `done_items` обнуляется на
            # каждой новой попытке, а `total_items` остаётся от первого замаха,
            # поэтому доведённая со второй попытки операция выглядела
            # «частичной». Журнал обнуления не знает — см. _own_journal_coverage.
            _done_q = int((_progress["done_items"] if _progress else 0) or 0)
            try:
                _goal = int((_progress["total_items"] if _progress else 0) or 0)
            except (TypeError, ValueError):
                _goal = 0
            # Журналом отвечаем только на один вопрос: закрыта ли ВСЯ цель за все
            # попытки. Если да — прогресс равен цели, и проверка недобора больше
            # не называет доведённую работу частичной. Если нет, счётчик очереди
            # остаётся как есть.
            #
            # Почему не «максимум из двух»: журнал пишут не только цели. Инвайт,
            # например, кладёт туда служебную строку про фолбэк-ссылку, и
            # покрытие выходило на единицу больше реальной работы — живой
            # Postgres показал done_items=21 при цели 20 и 13 при 12. Счётчик
            # прогресса врать не должен ни в одну сторону.
            # A full queue counter makes the coverage read irrelevant for these
            # two cases. Incomplete evidence and ordinary project execution
            # still read the journal; external actions and claim fences are unchanged.
            _skip_coverage = (
                (op_type == "check_accounts_health" or _restored_locally)
                and _progress is not None
                and _goal == _done_q
                and _goal > 0
            )
            _covered = 0 if _skip_coverage else await _own_journal_coverage(pool, op_id)
            _done_n = _goal if (_goal > 0 and _covered >= _goal) else _done_q
            _final_status = op_status.classify_final(
                result.get("status"),
                ok=_ok,
                failed=_failed,
                done_items=_done_n,
                total_items=(_progress["total_items"] if _progress else None),
            )
            # result["status"] обязан совпадать с тем, что легло в очередь: его
            # читают отчёты, мини-апп и кнопка повтора. Разъехавшись, они
            # показывали разный исход одной операции.
            result["status"] = _final_status
            log.info(
                "op_worker: op_id=%d op_type=%s phase=result_computed → %s in %.1fs (ok=%d failed=%d)",
                op_id, op_type, _final_status, elapsed, _ok, _failed,
            )
            # Circuit breaker: считаем ТОЛЬКО реальные сбои исполнения.
            #
            # Предохранитель существует, чтобы остановить владельца, у которого
            # операции ломаются на ходу (аккаунты умирают, сеть, Telegram). Но
            # исполнители возвращают status='failed' и на чисто КОНФИГУРАЦИОННЫХ
            # отказах — «аудитория пуста», «не указана группа», «нет активных
            # аккаунтов». Таких возвратов в op_worker десятки.
            #
            # Из-за этого три подряд неверно заполненные формы (например запуск
            # инвайта, когда парсер ещё не собирал аудиторию) открывали цепь — и
            # ВСЕ операции владельца на 30 минут начинали молча откладываться.
            # Снаружи это выглядит как «ничего не работает»: операция уходит в
            # «ожидает» и не стартует, причём без единого объяснения.
            #
            # Признак конфигурационного отказа: исполнитель не тронул НИ ОДНОЙ
            # цели (ok=0 и failed=0) и не бросил исключение — то есть он отказал
            # ДО работы, а не сломался в ней. Исключения учитываются отдельно,
            # ниже по коду, и предохранителя не теряют.
            _config_refusal = _final_status == "failed" and _ok == 0 and _failed == 0
            if _config_refusal:
                log.info(
                    "op_worker: op_id=%d — отказ до начала работы (%s), "
                    "предохранитель не трогаем",
                    op_id, (result.get("summary") or "")[:80],
                )
            else:
                # partial считаем успехом ДЛЯ ПРЕДОХРАНИТЕЛЯ: цепь существует,
                # чтобы остановить владельца, у которого операции ломаются
                # целиком. Операция, взявшая часть целей, — доказательство
                # обратного: Telegram нас пускает. Открыв цепь на партиалах, мы
                # бы глушили ровно те массовые операции, которым по их природе
                # положено терять часть целей (инвайт, DM).
                # Телеметрия предохранителя — ПОБОЧКА: её сбой не должен ронять
                # УЖЕ ИСПОЛНЕННУЮ операцию в «оборвалась» (работа сделана, статус
                # пишется ниже). Рядом pacing_engine обёрнут по той же причине.
                try:
                    await _circuit_breaker_record(owner_id, op_status.is_productive(_final_status))
                except Exception as _cbe:
                    log_exc_swallow(log, f"op_worker: circuit breaker record op={op_id}: {_cbe}")
            # Adaptive pacing: record result for learning
            _productive = op_status.is_productive(_final_status)
            try:
                session_simulator.record_success(op_type, 0, elapsed) if _productive else session_simulator.record_failure(op_type, 0, elapsed)
            except Exception as _sse:
                log_exc_swallow(log, f"op_worker: session_simulator record op={op_id}: {_sse}")
            # ML pacing engine: feed success/failure so get_multiplier() learns
            try:
                get_pacing_engine().record_result(
                    success=_productive, action_type=op_type
                )
            except Exception as e:
                log.warning("pacing_engine record_result failed for op %d: %s", op_id, e)
            # Честное зеркало: при «мягком» провале (исполнитель вернул
            # status='failed' с reason/summary, без исключения) error_msg НЕ
            # заполнялся, а operation_status читает summary/error_msg → пользователь
            # видел «Ошибка» без причины. Пишем error_msg из reason/summary.
            _err_text = None
            if _final_status in ("failed", op_status.PARTIAL):
                _err_text = (str(result.get("reason") or result.get("summary") or "").strip()[:300]) or None
            # Самая важная запись операции: ОДИН повтор. На сбое без повтора
            # строка оставалась 'running', а код ниже рапортовал владельцу
            # «выполнена» — и через сторож зависших та же операция поднималась
            # заново, давая второй отчёт о той же работе.
            project_fence = (" AND owner_id=$6 AND claimed_by=$7 AND started_at=$8 AND status='running'"
                             if outcome_claimed_at is not None else "")
            if health_claimed_at is not None:
                from services import account_health_verdict as _health_verdict
                project_fence += _health_verdict.NO_DEFERRED_INTENT
            project_args = ((owner_id, _WORKER_ID, outcome_claimed_at)
                            if outcome_claimed_at is not None else ())
            _closed = await _op_closed_by_us(
                pool, op_id,
                "UPDATE operation_queue SET status=$3, finished_at=now(), result=$1::jsonb, "
                # Исполнитель отработал — накопленное ожидание флота больше не
                # относится к делу. Без сброса повтор этой же операции по другой
                # причине унаследовал бы старую отметку и провалился бы на первом
                # же занятом флоте.
                "acct_wait_since=NULL, "
                # Счётчик прогресса доводим до покрытия журнала: иначе статус
                # говорил «выполнено», а полоса рядом — «177 из 380», потому что
                # done_items обнулился на повторе. Только вперёд (GREATEST),
                # чтобы не отнять уже показанное.
                "done_items=GREATEST(COALESCE(done_items, 0), $5::int), "
                "error_msg=COALESCE($4, error_msg) "
                f"WHERE id=$2 AND status NOT IN {op_status.sql_terminal_list()}" + project_fence,
                json.dumps(result, ensure_ascii=False),
                op_id,
                _final_status,
                _err_text,
                _done_n,
                *project_args,
                log_ctx=f"[run_op_done op={op_id}]",
                final_status=_final_status,
            )
            # Without an acknowledgement for this write we cannot attribute
            # the result to this handler or announce it again. Target journal
            # evidence and follow-up recovery remain independent.
            if not _closed:
                if health_claimed_at is not None:
                    await _health_verdict.settle_deferred_intent(
                        pool, op_id, owner_id, _WORKER_ID, health_claimed_at)
                return
            acknowledged_status = _final_status
            # Графики, память организма и подписанный аудит — одной дверью:
            # см. _announce_op_outcome (блок был скопирован на каждый путь
            # завершения, и каждый новый путь терял его целиком).
            await _announce_op_outcome(
                pool, op_id, owner_id, op_type, params, _final_status,
                result.get("ok"), result.get("failed"),
                result.get("summary") or "",
                duration_s=time.monotonic() - _t_started)
            # Autopost v2: рекуррентная переочередь постинг-операций в СВОИ каналы.
            # repeat_interval_min>0 → после успешного прогона ставим следующий с
            # scheduled_for=now()+interval. Только постинг-op'ы (allowlist) — чтобы
            # аккаунт-действия не зациклились. repeat_count (если задан) декрементим.
            # partial тоже продлевает расписание: иначе один сбойный канал в
            # серии навсегда обрывал автопостинг — операция закрывалась не
            # «done», следующий запуск не ставился, и владелец узнавал об этом
            # только по тишине в канале.
            if _final_status != op_status.CANCELLED:
                await _reschedule_recurring(
                    pool, bot, op_id, owner_id, op_type, params,
                    productive=op_status.is_productive(_final_status),
                    why=(result.get("reason") or result.get("summary") or "")[:200],
                    stop_reason=result.get("recurring_stop_reason") or "",
                )
            # Audit trail: write operation completion to operation_audit.
            # Outcome согласован с финальным статусом — провал не пишется как success.
            _audit_outcome = {
                op_status.DONE: "success",
                op_status.PARTIAL: "partial",
            }.get(_final_status, "failed")
            _op_summary = result.get("summary", "")
            _acc_ids_done = params.get("account_ids") or []
            if _acc_ids_done:
                for _audit_acc_id in _acc_ids_done:
                    await _audit(
                        pool,
                        owner_id,
                        op_type,
                        _audit_outcome,
                        operation_id=op_id,
                        account_id=int(_audit_acc_id),
                        duration_ms=int(duration_seconds * 1000),
                    )
            else:
                await _audit(
                    pool,
                    owner_id,
                    op_type,
                    _audit_outcome,
                    operation_id=op_id,
                    duration_ms=int(duration_seconds * 1000),
                )

            # Physics Engine + Compliance telemetry (fire-and-forget с удержанием
            # ссылки — класс 14; compliance-запись = аудит-след, терять нельзя).
            try:
                from services import physics_engine as _pe
                from services import compliance_engine as _ce
                from services.bg_tasks import spawn
                _dur_ms = int(duration_seconds * 1000)
                _outcome = result.get("status", "success")
                _comp_outcome = "success" if _outcome == "done" else _outcome
                if _acc_ids_done and _audit_outcome == "success":
                    for _tid in _acc_ids_done:
                        spawn(
                            _pe.record_telemetry(
                                pool, int(_tid), owner_id, op_type, _audit_outcome, 0, _dur_ms
                            )
                        )
                elif _acc_ids_done:
                    # Partial/failed describe this operation's audit receipt,
                    # not the selected accounts. Physics has never accepted
                    # these values. Don't turn a local outcome into risk evidence.
                    _reliability_metric(
                        "infragram_op_physics_samples_omitted_total",
                        len(_acc_ids_done), audit_outcome=_audit_outcome,
                    )
                spawn(
                    _ce.record(pool, owner_id, None, op_type, _comp_outcome, op_id)
                )
            except Exception as e:
                log_exc_swallow(log, f"physics/compliance telemetry failed for op {op_id}: {e}")

            summary = str(_op_summary or "")
            # Кнопки — лишь дополнение к сохранённому результату. Ошибка
            # упаковки callback не должна лишать владельца всего отчёта.
            _report_markup = None
            try:
                from aiogram.utils.keyboard import InlineKeyboardBuilder
                from bot.callbacks import BmCb, StrikeCb, MassPubCb, MassOpCb
                from services import operation_bus

                kb = InlineKeyboardBuilder()
                # Partial-fail → retry: повторить ТОЛЬКО неудавшиеся цели, а не всю
                # операцию. Перезапуск целиком тратит лимиты аккаунтов и повторно
                # обрабатывает успешные цели (дубли постов, повторные вступления).
                #
                # mass_publish имеет собственный обработчик (умеет переносить медиа);
                # для остальных типов кнопка появляется, только если op_type объявил
                # retry_targets — то есть operation_log.target у него однозначно
                # обратим в цель. Молча угадывать нельзя: повтор ушёл бы не туда.
                if op_type == "mass_publish" and _failed > 0:
                    kb.button(
                        text=f"🔁 Повторить неудавшиеся ({_failed})",
                        callback_data=MassPubCb(action="retry_failed", target_id=op_id),
                    )
                elif _failed > 0 and operation_bus.supports_retry_failed(op_type):
                    kb.button(
                        text=f"🔁 Повторить неудавшиеся ({_failed})",
                        callback_data=MassOpCb(action="retry_targets", op_id=op_id),
                    )
                elif _final_status == op_status.PARTIAL:
                    # Недоведённая операция с НУЛЁМ упавших целей: она остановилась
                    # до того, как дошла до остальных (кончились аккаунты, флуд,
                    # лимит). Кнопки повтора упавших здесь быть не может, и без этой
                    # ветки владелец читал «частично выполнена» вообще без выхода —
                    # продолжить можно было только через меню. Повтор безопасен:
                    # уже взятые цели исполнитель пропустит.
                    _left_items = 0
                    try:
                        _total_items = int((_progress["total_items"] if _progress else 0) or 0)
                        _left_items = max(0, _total_items - _done_n)
                    except (TypeError, ValueError):
                        _left_items = 0
                    kb.button(
                        text=("▶️ Продолжить"
                              + (f" (осталось {_left_items})" if _left_items else "")),
                        callback_data=MassOpCb(action="retry_op", op_id=op_id),
                    )
                # Связка модулей: следующий шаг по тому, что операция произвела
                # (база → инвайт, новые аккаунты → прогрев, каналы → папка/админ).
                # Тот же источник шагов, что у плашки итога в мини-аппе.
                try:
                    from services import op_chain as _op_chain
                    from bot.handlers.op_chain import add_chain_buttons

                    add_chain_buttons(kb, op_id, _op_chain.steps_for(
                        op_type, _final_status, params,
                        result if isinstance(result, dict) else {}))
                except Exception:
                    log_exc_swallow(log, f"op_chain: шаги для op {op_id} не собраны")
                kb.button(
                    text="📋 Детали операции",
                    callback_data=BmCb(action="op_detail", op_id=op_id),
                )
                # For strike operations add a direct shortcut to strike history
                if op_type == "strike":
                    kb.button(
                        text="📜 История жалоб",
                        callback_data=StrikeCb(action="history"),
                    )
                kb.adjust(1)
                _report_markup = kb.as_markup()
            except Exception:
                log_exc_swallow(log, f"op_worker: клавиатура отчёта op={op_id} не собрана")
            # Strike summaries can be very long (one block per target × many accounts).
            # Telegram messages cap at 4096 chars; truncate to leave room for the header.
            _notify_icon = op_status.icon(_final_status)
            _notify_verb = op_status.label(_final_status)
            _notify_header = _operation_notice_title(
                op_id, op_type, f"{_notify_verb} за {duration_seconds}с", _notify_icon) + "\n"
            _max_summary = 4096 - len(_notify_header) - 50
            _summary_notify = summary[:_max_summary] + ("…" if len(summary) > _max_summary else "")
            # Плановая операция, которую владелец не запускал, отчитывается
            # только когда нашла НОВОЕ: ежедневное «проверено, всё чисто» и
            # «отлёжка: постов 0» каждые 15 минут — шум.
            if await _scheduled_report_wanted(pool, owner_id, op_type, params, result,
                                              _final_status, summary):
                await db.notify_if_enabled(
                    pool,
                    bot,
                    owner_id,
                    "op_complete",
                    _notify_header + _summary_notify,
                    reply_markup=_report_markup,
                    dedup_key=f"done:{op_id}",
                    link=_operation_notice_link(op_id),
                )
            # Фиксируем исход в Infrastructure Memory для всех аккаунтов из params
            try:
                from services.infra_memory import record_account_op

                _mem_ok = op_status.is_productive(_final_status)
                for _acc_id in params.get("account_ids") or []:
                    record_account_op(
                        int(_acc_id), op_type, success=_mem_ok, duration_s=duration_seconds
                    )
            except Exception as e:
                log_exc_swallow(log, f"infra_memory record_account_op (success) failed for op {op_id}: {e}")

            # Memory Feedback Loop: mark linked intent as completed
            try:
                from database import db as _db

                intent_row = await _db.get_intent_by_op(pool, op_id)
                if intent_row:
                    await _db.update_intent_status(
                        pool, intent_row["id"], intent_row["owner_id"], "completed"
                    )
                    await _db.save_intent_feedback(
                        pool,
                        intent_row["id"],
                        intent_row["owner_id"],
                        {
                            "op_id": op_id,
                            "actual_done": result.get("ok", 0),
                            "actual_duration_s": duration_seconds,
                            "op_type": op_type,
                        },
                    )
            except Exception as _ie:
                log.debug("intent feedback link: %s", _ie)

        except Exception as e:
            # ИСКЛЮЧЕНИЕ ПОСЛЕ ЗАКРЫТИЯ — НЕ ПРОВАЛ ОПЕРАЦИИ. Этот обработчик
            # накрывает весь успешный путь, включая всё, что идёт ПОСЛЕ записи
            # терминального статуса: отчёт владельцу, графики, подписанный
            # аудит, память организма. Одна ошибка там (429 от Bot API на
            # сообщении, недоступный график) превращала выполненную операцию в
            # провал: владелец получал «❌» вслед за «✅», аккаунтам писался
            # неуспех — то есть падал trust и губернатор тормозил ВЕСЬ флот, —
            # а на графике одна операция давала два исхода. Сам статус в БД при
            # этом не менялся: и запись провала, и `_maybe_requeue` стоят под
            # `status NOT IN terminal`. То есть от провала здесь оставались
            # ровно последствия, и ни одного полезного.
            if await _failed_after_the_op_was_closed(
                pool, op_id, op_type, e, acknowledged_status=acknowledged_status,
            ):
                return
            # A generic operation exception has no receipt tying it to a
            # specific account or current authorization. Leave session state
            # to the account-level checks; the operation still fails normally.
            if _is_dead_session_error(f"{type(e).__name__}: {e}"):
                log.warning("op_worker: session_failure_unattributed op=%d (%s)",
                            op_id, type(e).__name__)
            else:
                log.exception("op_worker: op %d failed: %s", op_id, e)
            _failure_preview = _operation_exception_preview(e)
            # Фиксируем ошибку в Infrastructure Memory
            try:
                from services.infra_memory import record_account_op

                for _acc_id in params.get("account_ids") or []:
                    record_account_op(
                        int(_acc_id), op_type, success=False, error=_failure_preview[:100]
                    )
            except Exception as e2:
                log_exc_swallow(log, f"infra_memory record_account_op (error) failed for op {op_id}: {e2}")
            # Попытаться поставить на повтор перед тем как помечать как failed
            requeued = await _maybe_requeue(pool, op_id, e, params, op_type,
                                            bot=bot, owner_id=owner_id,
                                            dispatch_claimed_at=row.get("dispatch_claimed_at"))
            if not requeued:
                # Исключение не отменяет того, что уже сделано. Исполнитель не
                # успел вернуть result, поэтому счётчики берём из журнала
                # целей, а статус — у той же классификации, что и на успешном
                # пути: недоведённая работа по модели состояний называется
                # 'partial', а не 'failed' (см. services/op_status). Раньше
                # операция, разославшая 150 приглашений из 380 и упавшая,
                # показывала владельцу ровный провал без цифр — то есть
                # «ничего не вышло» на израсходованном лимите 150 аккаунтов.
                _crash_ok, _crash_failed = await _journal_counters(pool, op_id)
                _crash_prog = await _safe_fetchrow(
                    pool,
                    "SELECT done_items, total_items FROM operation_queue WHERE id=$1",
                    op_id, log_ctx=f"[run_op_crash_progress op={op_id}]")
                _crash_status = op_status.classify_final(
                    op_status.FAILED, ok=_crash_ok, failed=_crash_failed,
                    done_items=(_crash_prog["done_items"] if _crash_prog else None),
                    total_items=(_crash_prog["total_items"] if _crash_prog else None))
                _crash_result = _normalize_result(
                    {"status": _crash_status, "ok": _crash_ok,
                     "failed": _crash_failed, "reason": _failure_preview[:300],
                     "summary": (f"Операция оборвалась: {_failure_preview[:120]}"
                                 + (f" · успело: {_crash_ok}" if _crash_ok else ""))},
                    op_type, round(time.monotonic() - _t_start, 1))
                _dispatch_at = row.get("dispatch_claimed_at")
                _failure_scope = (owner_id, _WORKER_ID, _dispatch_at) if _dispatch_at is not None else ()
                _failure_fence = (
                    " AND status='running' AND owner_id=$5 AND claimed_by=$6 AND started_at=$7 "
                    "AND pause_requested IS NOT TRUE AND requires_approval IS NOT TRUE "
                    "AND (scheduled_for IS NULL OR scheduled_for<=now())"
                    if _failure_scope else ""
                )
                _fail_closed = await _op_closed_by_us(
                    pool, op_id,
                    "UPDATE operation_queue SET status=$3, finished_at=now(), error_msg=$1, "
                    "result=$4::jsonb, acct_wait_since=NULL "
                    f"WHERE id=$2 AND status NOT IN {op_status.sql_terminal_list()}" + _failure_fence,
                    _failure_preview,
                    op_id,
                    _crash_status,
                    json.dumps(_crash_result, ensure_ascii=False),
                    *_failure_scope,
                    log_ctx=f"[run_op_failed op={op_id}]",
                    final_status=_crash_status,
                )
                # Ноль строк = операция уже в терминальном статусе, и почти
                # всегда это ОТМЕНА владельцем: он нажал «Отменить», исполнитель
                # в этот момент оборвался, и мы пришли сюда с исключением.
                # Отмену не переписываем и не докладываем о ней как об ошибке —
                # иначе владелец получает «❌ завершилась с ошибкой» на то, что
                # сам только что остановил. Незаписанный финал — такой же стоп,
                # и разбирает оба случая общая дверь.
                if not _fail_closed:
                    if _failure_scope:
                        await _park_failed_dispatch_if_held(pool, op_id, owner_id, _dispatch_at)
                    return
                # Метрика и подпись — как на успешном пути. Без них самая
                # важная категория исхода (операция упала) не попадала ни на
                # график infragram_operations_total, ни в подписанный
                # аудит-трейл, который обещает единый choke point и ВСЕ
                # операции. Видно её было только в логе процесса.
                await _announce_op_outcome(
                    pool, op_id, owner_id, op_type, params, _crash_status,
                    _crash_ok, _crash_failed, _failure_preview,
                    duration_s=time.monotonic() - _t_started)
                # Circuit breaker: record failure
                await _circuit_breaker_record(owner_id, False)
                # ML pacing engine: feed failure with flood/ban granularity
                try:
                    _kind = _classify_op_error(e)
                    get_pacing_engine().record_result(
                        success=False,
                        is_flood=_kind in ("flood", "peer_flood"),
                        is_ban=_kind == "fatal",
                        action_type=op_type,
                    )
                except Exception as e3:
                    log.warning("pacing_engine record_result (error) failed for op %d: %s", op_id, e3)
                # Audit trail: write final failure to operation_audit for all related accounts
                _err_str = _failure_preview[:400]
                # Исход в аудите согласован со статусом, как на успешном пути:
                # операция, взявшая часть целей, не пишется как чистый провал.
                _crash_outcome = (
                    "partial" if _crash_status == op_status.PARTIAL else "failed")
                _acc_ids_for_audit = params.get("account_ids") or []
                if _acc_ids_for_audit:
                    for _audit_acc_id in _acc_ids_for_audit:
                        await _audit(
                            pool,
                            owner_id,
                            op_type,
                            _crash_outcome,
                            operation_id=op_id,
                            account_id=int(_audit_acc_id),
                            error_msg=_err_str,
                        )
                else:
                    # No account_ids — write one audit entry with no account_id
                    await _audit(
                        pool,
                        owner_id,
                        op_type,
                        _crash_outcome,
                        operation_id=op_id,
                        error_msg=_err_str,
                    )
                retry_row = await _safe_fetchrow(
                    pool,
                    "SELECT retry_count, max_retries FROM operation_queue WHERE id=$1",
                    op_id,
                    log_ctx=f"[run_op_retry_info op={op_id}]",
                )
                retry_info = ""
                if retry_row:
                    rc = retry_row["retry_count"] or 0
                    # Ноль — «не повторять», а не «три»: иначе владельцу
                    # показывалось «Попыток: 1/3» у операции без ретраев.
                    mr = (3 if retry_row["max_retries"] is None
                          else int(retry_row["max_retries"]))
                    if rc > 0:
                        retry_info = f"\nПопыток: {rc}/{mr} — лимит исчерпан"
                    else:
                        retry_info = "\nОшибка не повторяется (фатальная)"
                await _notify_operation_failed_attempt(
                    pool, bot, owner_id, op_id, op_type, _crash_status, _failure_preview, retry_info)

                # Расписание переживает и аварийный исход. Сюда попадают только
                # исчерпавшие повторы (retry уже сказал «нет»), а раньше этот
                # путь вообще не знал про продление: операция с расписанием,
                # упавшая с исключением, обрывала автопостинг молча и навсегда.
                await _reschedule_recurring(
                    pool, bot, op_id, owner_id, op_type, params,
                    productive=False, why=_failure_preview[:200],
                )

        finally:
            if progress_task and not progress_task.done():
                progress_task.cancel()
            await release_operation_accounts(op_id)
            _claim_ledger.pop(int(op_id), None)
            elapsed_total = time.monotonic() - _t_start
            duration_seconds_total = round(elapsed_total, 1)
            log.info(
                "op_worker: op_id=%d op_type=%s finished (total %.1fs, duration_seconds=%.1f)",
                op_id,
                op_type,
                elapsed_total,
                duration_seconds_total,
            )
            async with _active_lock:
                _active_op_ids.discard(op_id)


async def _reference_media_bytes(pool, owner_id: int, refs, acc_ids) -> bytes | None:
    """Фото из канала-референса для иллюстрации поста. Пробуем через доступный
    аккаунт операции прочитать пару референсов и скачать фото. Fail-soft → None
    (нет аккаунта/доступа/фото). FloodWait не копим на флот: ловим и переходим к
    следующему источнику (в итоге — ИИ-генерация)."""
    if not refs or not acc_ids:
        return None
    import random as _random
    from database import db as _db
    from services import account_manager as _am
    acc = None
    for aid in acc_ids[:3]:
        try:
            acc = await _db.get_account_for_telethon(pool, int(aid), owner_id)
        except Exception:
            acc = None
        if acc and acc.get("session_str"):
            break
    if not acc or not acc.get("session_str"):
        return None
    _refs = [r for r in refs if r]
    _random.shuffle(_refs)
    for ref in _refs[:3]:
        try:
            data = await _am.fetch_channel_photo(acc["session_str"], ref, _acc=acc)
            if data:
                return data
        except Exception:
            # FloodWait/мёртвая сессия/недоступный референс — пробуем следующий.
            continue
    return None


def _project_publication_refused(params: dict, reason: str) -> dict:
    result = {"status": "failed", "summary": reason, "project_publish_scope_refused": True}
    if params.get("repeat_interval_min"):
        result["summary"] = f"{reason} Расписание остановлено. Подтвердите новый запуск."
        result["recurring_stop_reason"] = reason
    return result


async def _review_queued_publication_copy(pool, owner_id: int, op_id: int, params: dict) -> str | None:
    """Ранее поставленная копия тоже проверяет исходный выбор перед исполнением."""
    if params.get("cloned_from_op") is None or params.get("_publication_catalog_since") is not None:
        return None
    from services.security import validate_integer

    source_id = validate_integer(str(params["cloned_from_op"]), min_val=1, max_val=2**63 - 1)
    op_type = await pool.fetchval(
        "SELECT op_type FROM operation_queue WHERE id=$1 AND owner_id=$2", op_id, owner_id,
    )
    if source_id is None or op_type not in _obus_reg.CATALOG_PUBLICATION_TYPES:
        return _obus_reg.CATALOG_PUBLISH_REVIEW_MESSAGE
    try:
        params["_publication_catalog_since"] = await _obus_reg.check_catalog_publish_derivation(
            pool, owner_id, op_type, params, source_id, copying=True,
        )
    except _obus_reg.ProjectPublishReviewRequired as exc:
        return str(exc)
    if params.get("project_id") is not None:
        params.setdefault("_project_scope_since", params["_publication_catalog_since"])
    return None


async def _exec_bulk_join(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Вступить в список каналов/групп несколькими аккаунтами."""
    account_ids = [int(i) for i in (params.get("account_ids") or [])]

    accounts = await resource_selector.select_all_active(
        pool,
        owner_id,
        include_ids=account_ids or None,
        action_type="join",
        respect_daily_budget=True,  # долговечность: щадим выжатые аккаунты
    )

    accounts = await _claim_available_accounts(op_id, accounts, owner_id)
    used_acc_ids = [int(a["id"]) for a in accounts]

    if not accounts:
        return {
            "status": "requeue",
            "summary": "⏳ Массовое вступление: флот занят другими операциями или исчерпал суточный лимит действий — операция в очереди",
        }

    try:
        return await _exec_bulk_join_inner(pool, bot, op_id, owner_id, params, accounts)
    finally:
        await release_accounts(used_acc_ids)


async def _exec_bulk_join_inner(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict, accounts
) -> dict:
    from services import account_manager
    from services.flood_engine import (
        gaussian_delay,
        recommended_delay,
        record_peer_flood,
    )

    links = params.get("links") or params.get("targets") or []
    delay_mode = params.get("delay_mode", "smart")
    ok_count = 0
    fail_count = 0
    step = 0
    skipped_by_limit = 0
    # Аккаунты, у которых суточный счёт не прочитался. Считаем отдельно: для
    # владельца это другая причина пропуска, и молчать о ней нельзя.
    skipped_unknown_limit = 0
    _limit_cut = 0  # целей, не отработанных из-за дневного лимита
    failed_links: list[str] = []
    _JOIN_DAY_LIMITS = {"fast": 20, "normal": 15, "slow": 8, "smart": 12}
    day_limit = _JOIN_DAY_LIMITS.get(delay_mode, 12)

    if not links:
        return {
            "status": "done",
            "ok": 0,
            "failed": 0,
            "skipped_accounts": 0,
            "failed_links": [],
            "summary": "Список ссылок пуст — нечего выполнять.",
        }

    # proxy_mode: "bound" (default) = use account's bound proxy
    #             "relay" = strip proxy, force CF relay for all accounts
    proxy_mode = params.get("proxy_mode", "bound")

    total_steps = len(links) * len(accounts)
    await _safe_execute(
            pool,
        "UPDATE operation_queue SET total_items=$1 WHERE id=$2", total_steps, op_id
    )

    # Аккаунты, изолированные из-за сбоя bound-прокси (смена IP ломает auth key).
    # Объявляем до цикла — иначе NameError при первом же proxy_error.
    isolated_accounts: set[int] = set()

    # Идемпотентность повтора. Операция перезапускается целиком — после сетевой
    # ошибки (_maybe_requeue), после флуд-паузы, после сброса зависшей. Без этой
    # выборки каждый такой перезапуск снова вступал в каналы, где аккаунт уже
    # состоит: Telegram считает повторный joinChannel в лимит вступлений и в
    # давление, ведущее к PEER_FLOOD, а дневной счётчик аккаунта выгорал на уже
    # сделанной работе. Повтор после блипа сети сам поднимал риск бана.
    _budget_left_by_acc = await _budget_remaining(pool, [int(a["id"]) for a in accounts])
    _already_joined = await completed_account_targets(pool, op_id, "join")
    if _already_joined:
        log.info(
            "bulk_join op=%d: повтор прогона, пропускаю %d уже выполненных пар "
            "(аккаунт, ссылка)", op_id, len(_already_joined),
        )

    # Аккаунты вступают параллельно, по BULK_JOIN_PARALLEL одновременно (как
    # INVITE_PARALLEL у инвайта). Раньше — строго по одному с паузой между ними:
    # 50 аккаунтов в один канал шли около двух часов, и владелец видел, что
    # «начала работу лишь часть флота». Темп КАЖДОГО аккаунта (паузы между его
    # ссылками, суточный лимит, бюджет) прежний: Telegram считает его на
    # аккаунт, у каждого своя сессия и свой прокси.
    import os as _os_bj
    try:
        _parallel = max(1, int(_os_bj.getenv("BULK_JOIN_PARALLEL", "4")))
    except (TypeError, ValueError):
        _parallel = 4
    _slots = asyncio.Semaphore(_parallel)
    _cancelled: list = []

    async def _join_account(acc_idx: int, acc) -> None:
        async with _slots:
            if not _cancelled:
                await _join_account_body(acc_idx, acc)

    async def _join_account_body(acc_idx: int, acc) -> None:
        nonlocal ok_count, fail_count, step, skipped_by_limit, _limit_cut
        nonlocal skipped_unknown_limit
        if acc["id"] in isolated_accounts:
            return
        if proxy_mode == "relay":
            # Strip bound proxy — Telethon will use CF relay instead
            acc_dict = {**dict(acc), "proxy_url": None, "enforce_proxy": False}
        else:
            acc_dict = dict(acc)
        try:
            joins_today = await pool.fetchval(
                "SELECT COUNT(*) FROM operation_audit "
                # 'ok' пишут накрутки (boost_subscribers) — это те же join.
                "WHERE account_id=$1 AND action='join' AND result IN ('success', 'ok') "
                "AND occurred_at > NOW() - INTERVAL '24 hours'",
                acc["id"],
            )
        except Exception:
            # НЕ ПРОЧИТАЛИ — значит не знаем, сколько аккаунт уже сделал за
            # сутки. Раньше здесь стоял ноль, и это читалось как «ничего не
            # делал»: аккаунт получал полную дневную норму заново, то есть
            # лимит, который и существует против бана, на этот прогон
            # выключался. Теперь неизвестный счёт считаем ИСЧЕРПАННЫМ и
            # аккаунт на этом прогоне не трогаем: операция идёт остальными
            # аккаунтами, а владелец видит причину в итоге. Пропустить сутки
            # для одного аккаунта дешевле, чем удвоить его дневную норму.
            log.error('bulk_join: счёт join за сутки НЕ ПРОЧИТАН acc=%s — '
                      'аккаунт пропущен, чтобы не выдать ему норму заново',
                      acc.get('id'), exc_info=True)
            _reliability_metric('infragram_daily_limit_read_failures_total',
                                where='join')
            skipped_unknown_limit += 1
            return
        if (joins_today or 0) >= day_limit:
            log.info(
                "bulk_join: аккаунт %s достиг дневного лимита join (%d), пропуск",
                acc_dict.get("phone"),
                day_limit,
            )
            skipped_by_limit += 1
            return
        # Риск-пульс (Волна S/1B, fail-open): аккаунт с недавним СЕРЬЁЗНЫМ
        # ограничением не трогаем в массовой операции — уводим от риска повторного
        # бана. Нет сигнала/ошибка → работаем как раньше (не блокируем ядро).
        if await _infra_mem.is_account_quarantined(pool, acc["id"]):
            log.info(
                "bulk_join: аккаунт %s в карантине (недавнее ограничение), пропуск",
                acc_dict.get("phone"),
            )
            skipped_by_limit += 1
            return
        _done_today = int(joins_today or 0)
        # Общий суточный бюджет риск-действий (account_budget) тоже держим по
        # ходу: на старте аккаунт с остатком 1 проходит отбор. Бюджет считает
        # каждую попытку (и неудачную — это тоже запрос к Telegram).
        _budget_left = _budget_left_by_acc.get(int(acc["id"]))
        for i, link in enumerate(links):
            # Уже вступали этим аккаунтом в эту ссылку на прошлом прогоне —
            # цель закрыта, второй joinChannel только жжёт лимит и риск.
            # Считаем её успешной: работа сделана, и отчёт обязан это отражать,
            # иначе владелец увидит «выполнено 12 из 50» на полностью
            # доведённой операции.
            if (int(acc["id"]), str(link)) in _already_joined:
                ok_count += 1
                step += 1
                await _safe_execute(
                    pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                    op_id,
                    log_ctx=f"[bulk_join_skip_done op={op_id}]",
                )
                continue
            # Дневной лимит держим ВНУТРИ прогона. Раньше joins_today сверялся
            # только перед первой целью аккаунта, после чего аккаунт отрабатывал
            # ВЕСЬ список: лимит 12 при 50 целях давал 50 действий.
            if _done_today >= day_limit or (
                    _budget_left is not None and _budget_left <= 0):
                _limit_cut += 1
                continue
            if await _is_cancelled(pool, op_id):
                _cancelled.append(True)
                return
            step += 1
            if _budget_left is not None:
                _budget_left -= 1
            t0 = time.monotonic()
            flood_wait = 0
            try:
                res = await account_manager.join_channel(
                    acc["session_str"], link, _acc=acc_dict
                )
                # Proxy error → do NOT retry with different IP (causes auth key collision).
                # Instead, mark account as proxy-broken and skip remaining links.
                if res.get("proxy_error") and proxy_mode == "bound":
                    # Изолируем аккаунт (транспорт-клиент переиспользуется на все ссылки —
                    # после сбоя подключения следующие ссылки всё равно упадут так же).
                    # НО причину даём честную: аккаунту без назначенного прокси нельзя
                    # писать «исправьте прокси» — это уводит чинить несуществующее.
                    _logmsg, _usermsg = _proxy_skip_reason(acc)
                    log.warning("bulk_join: acc=%s %s", acc_dict.get("phone", "?"), _logmsg)
                    await _journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id)"
                        " VALUES($1,$2,$3,'error',$4,$5)",
                        op_id, step, link, _usermsg, int(acc["id"]),
                        log_ctx=f"[bulk_join_proxy_skip op={op_id}]",
                    )
                    isolated_accounts.add(acc["id"])
                    break  # stop all remaining links for this account
                # peer_flood=True means account-level join rate-limit (PEER_FLOOD).
                # This is NOT a channel ban — apply a cooldown and skip remaining
                # links for this account to avoid escalation to a real spamblock.
                if res.get("peer_flood"):
                    fail_count += 1
                    _peer_flood_wait = 48 * 3600
                    err_str = res.get("error", "PeerFlood")[:200]
                    log.warning(
                        "op_worker bulk_join: PEER_FLOOD on acc=%s — cooldown %ds, skipping remaining links",
                        acc_dict.get("phone"),
                        _peer_flood_wait,
                    )
                    try:
                        await record_peer_flood(
                            pool,
                            acc["id"],
                            action_type="join",
                            operation_id=op_id,
                            cooldown_seconds=_peer_flood_wait,
                        )
                    except Exception:
                        log_exc_swallow(
                            log,
                            f"Сбой записи PeerFlood в flood_engine для аккаунта {acc['id']}",
                        )
                    _infra_mem.record_account_op(
                        acc["id"], "join", success=False, error="PeerFlood"
                    )
                    await _journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id) "
                        "VALUES($1,$2,$3,'error',$4,$5)",
                        op_id,
                        step,
                        link,
                        err_str,
                        int(acc["id"]),
                        log_ctx=f" [bulk_join op={op_id}]",
                    )
                    await _audit(
                        pool,
                        owner_id,
                        "join",
                        "peer_flood",
                        operation_id=op_id,
                        account_id=acc["id"],
                        target=link,
                        error_msg=err_str,
                        flood_wait_s=_peer_flood_wait,
                    )
                    await pool.execute(
                        "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                        op_id,
                    )
                    break  # stop all remaining links for this account
                # «Уже состоит в чате» — цель достигнута, а не ошибка: аккаунт
                # готов к выдаче прав и инвайту.
                if res.get("error") and not res.get("already_member"):
                    raise Exception(str(res["error"]))
                ok_count += 1
                dur_ms = int((time.monotonic() - t0) * 1000)
                await _journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id) "
                    "VALUES($1,$2,$3,'ok','joined',$4)",
                    op_id,
                    step,
                    link,
                    int(acc["id"]),
                    log_ctx=f" [bulk_join op={op_id}]",
                )
                await pool.execute(
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                    op_id,
                )
                _done_today += 1
                await _audit(
                    pool,
                    owner_id,
                    "join",
                    "success",
                    operation_id=op_id,
                    account_id=acc["id"],
                    target=link,
                    duration_ms=dur_ms,
                )
                try:
                    from services.flood_engine import record_success

                    await record_success(acc["id"], "join")
                except Exception:
                    log_exc_swallow(
                        log,
                        f"Сбой записи успешного join в flood_engine для аккаунта {acc['id']}",
                    )
                _infra_mem.record_account_op(
                    acc["id"], "join", success=True, duration_s=dur_ms / 1000
                )
            except Exception as e:
                fail_count += 1
                err_str = str(e)[:200]
                flood_wait = extract_flood_wait(e, err_str)
                if link not in failed_links:
                    failed_links.append(link)
                _infra_mem.record_account_op(
                    acc["id"], "join", success=False, error=err_str[:100]
                )
                if _is_dead_session_error(err_str):
                    try:
                        await pool.execute(
                            """UPDATE tg_accounts SET is_active=FALSE, acc_status='session_expired',
                                   status_reason=$2 WHERE id=$1 AND is_active=TRUE""",
                            acc["id"], f"Dead session (bulk_join): {err_str[:180]}",
                        )
                        log.warning("op_worker bulk_join: deactivated dead session acc_id=%s", acc["id"])
                    except Exception as e:
                        log.warning("bulk_join: dead session deactivate failed for acc %s: %s", acc["id"], e)
                elif flood_wait:
                    try:
                        from services.flood_engine import record_flood

                        await record_flood(pool, acc["id"], flood_wait, "join", op_id)
                    except Exception:
                        log_exc_swallow(
                            log,
                            f"Сбой записи flood в flood_engine для аккаунта {acc['id']}",
                        )
                else:
                    log.warning(
                        "op_worker bulk_join: link=%s acc=%s error: %s",
                        link,
                        acc_dict.get("phone"),
                        err_str,
                    )
                await _journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id) "
                    "VALUES($1,$2,$3,'error',$4,$5)",
                    op_id,
                    step,
                    link,
                    err_str,
                    int(acc["id"]),
                )
                await _audit(
                    pool,
                    owner_id,
                    "join",
                    "flood_wait" if flood_wait else "error",
                    operation_id=op_id,
                    account_id=acc["id"],
                    target=link,
                    error_msg=err_str,
                    flood_wait_s=flood_wait or None,
                )
                await _safe_execute(
                        pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                    op_id,
                )
            # После последней ссылки аккаунта пауза никого не бережёт: его
            # следующего действия в этой операции нет. Раньше она шла и после
            # единственной ссылки — флот из 50 аккаунтов вступал в один канал
            # около двух часов, и казалось, что работает лишь часть флота.
            if i == len(links) - 1:
                continue
            # Apply pacing based on delay_mode from params
            chaos = session_simulator.chaos_factor()
            # Ночной режим — по ЛОКАЛЬНОМУ времени аккаунта (гео прокси), а не сервера.
            tod = geo_tempo.local_factor(acc.get("geo_country"), account_id=acc["id"])
            if delay_mode == "fast":
                pause = gaussian_delay(67.5 * chaos, minimum=25.0, maximum=120.0)
            elif delay_mode == "normal":
                pause = gaussian_delay(45.0 * chaos * tod, minimum=20.0, maximum=100.0)
            elif delay_mode == "slow":
                pause = gaussian_delay(90.0 * chaos * tod, minimum=35.0, maximum=180.0)
            else:  # smart — adaptive anti-flood
                if i % 5 == 4:
                    pause = gaussian_delay(270.0 * chaos, minimum=120.0, maximum=420.0)
                else:
                    pause = gaussian_delay(82.5 * chaos, minimum=30.0, maximum=150.0)
                pause *= tod
            pause = max(pause, recommended_delay(acc["id"], "join"))
            # Базовый темп вступлений — под глобальным губернатором (давление флота).
            pause = await _governed_delay(pool, owner_id, pause)
            if flood_wait:
                pause = max(
                    pause,
                    gaussian_delay(
                        float(flood_wait) + 20.0,
                        minimum=float(flood_wait) + 5.0,
                        maximum=float(flood_wait) + 45.0,
                    ),
                )
            # Паузу, назначенную Telegram, прогон имеет право пересидеть только
            # до `_FLOOD_INLINE_MAX_S` — этот потолок согласован со сторожем
            # застоя (`_inline_pause_cap`). Длинный флуд пересиживался тут сырым
            # `asyncio.sleep` на всю назначенную длину: отмена владельца не
            # замечалась (она доходит опросом на витке цикла), слот и
            # арендованные аккаунты держались час и больше, а `done_items` при
            # этом не двигался — то есть прогон снимался как застойный за
            # соблюдение собственного анти-бан темпа, с расходом бюджета
            # живучести.
            #
            # Укоротить паузу нельзя: штраф назначил Telegram, и действие в
            # этом классе стоит аккаунта, а не задержки. Поэтому у аккаунта
            # заканчиваются остальные ссылки — штраф уже записан в
            # flood_engine, пейсинг и карантин его учтут, а остальной флот
            # продолжает работу. Так же поступает ветка PEER_FLOOD выше.
            if pause > _FLOOD_INLINE_MAX_S:
                log.warning(
                    "op_worker bulk_join: пауза Telegram %.0fс длиннее допустимой "
                    "%dс — аккаунт %s заканчивает на этом прогоне, остальной флот "
                    "продолжает", pause, _FLOOD_INLINE_MAX_S, acc_dict.get("phone"),
                )
                _reliability_metric("infragram_long_flood_stops_total", where="bulk_join")
                break
            await _pause_watching_for_cancel(pool, op_id, pause, "bulk_join_pace")

        # Небольшой разнос перед тем, как слот возьмёт следующий аккаунт.
        # Раньше здесь была пауза «смены аккаунта» 30–90 с (between_accounts_pause)
        # — она нужна одному IP, а у каждого аккаунта своя сессия и свой прокси.
        # На флоте из 50 аккаунтов она одна давала больше получаса ожидания.
        if acc_idx < len(accounts) - 1:
            await asyncio.sleep(random.uniform(4.0, 12.0))

    _results = await asyncio.gather(
        *[_join_account(i, a) for i, a in enumerate(accounts)], return_exceptions=True)
    for _r in _results:
        if isinstance(_r, BaseException):
            raise _r
    if _cancelled:
        return {
            "status": "cancelled",
            "ok": ok_count,
            "failed": fail_count,
            "skipped_accounts": skipped_by_limit,
            "failed_links": failed_links[:50],
            "summary": f"Отменено. Вступлено: {ok_count}, ошибок: {fail_count}",
        }

    parts = [f"Вступлено: {ok_count}", f"ошибок: {fail_count}"]
    if skipped_by_limit:
        parts.append(f"пропущено (лимит): {skipped_by_limit}")
    if skipped_unknown_limit:
        parts.append(
            f"пропущено (счёт за сутки не прочитан): {skipped_unknown_limit}")
    if _limit_cut:
        parts.append(f"не выполнено из-за дневного лимита: {_limit_cut}")
    return {
        "status": "done",
        "ok": ok_count,
        "failed": fail_count,
        "skipped_accounts": skipped_by_limit + skipped_unknown_limit,
        "failed_links": failed_links[:50],
        "summary": ", ".join(parts),
    }


async def _exec_find_contact(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Найти потерянный контакт по имени профиля + началу @username.

    Два прохода (см. services/contact_finder): нативный поиск (безопасно) + перебор
    @prefix+цифры через ResolveUsername с паузами/ротацией аккаунтов на FloodWait и
    ранней остановкой при совпадении имени. Резолв username — лёгкий вызов (легче
    инвайта), но всё равно паузим и не молотим вслепую (слой массовых действий).
    """
    from services import account_manager, contact_finder
    from services import global_search_engine as gse

    name = str(params.get("name") or "").strip()
    prefix = str(params.get("username_prefix") or "").lstrip("@").strip()
    digits = int(params.get("digits") or 0)
    offset = max(0, int(params.get("offset") or 0))
    account_ids = [int(i) for i in (params.get("account_ids") or [])]

    if not prefix or not contact_finder.valid_username(prefix + "0" * max(1, digits)):
        return {"status": "failed", "summary": "⚠️ Некорректное начало @username."}
    if digits < 1 or digits > 4:
        return {"status": "failed", "summary": "⚠️ Число цифр должно быть 1–4."}

    accounts = await resource_selector.select_all_active(
        pool, owner_id, include_ids=account_ids or None, action_type="default",
    )
    accounts = await _claim_available_accounts(op_id, accounts)
    used_acc_ids = [int(a["id"]) for a in accounts]
    if not accounts:
        return {"status": "failed", "summary": "⚠️ Нет свободных аккаунтов для поиска."}

    async def _log(target: str, status: str, message: str) -> None:
        await _journal_write(
            pool,
            "INSERT INTO operation_log(op_id, step_num, target, status, message)"
            " VALUES($1,0,$2,$3,$4)",
            op_id, target[:120], status, message[:400],
            log_ctx=f"[find_contact op={op_id}]",
        )

    found_all: dict[str, dict] = {}   # username(lower) → rec, дедуп между проходами
    matches: list[dict] = []

    def _record(rec: dict) -> bool:
        """Вернёт True, если это совпадение по имени (для раннего стопа)."""
        key = (rec.get("username") or "").lower()
        if key and key not in found_all:
            found_all[key] = rec
        if contact_finder.name_matches(rec.get("name"), name):
            if not any((m.get("username") or "").lower() == key for m in matches):
                matches.append(rec)
            return True
        return False

    try:
        # ── Проход 1: нативный поиск (safe, мгновенно) ───────────────────────────
        acc0 = dict(accounts[0])
        for q in filter(None, [prefix, name]):
            try:
                res = await asyncio.wait_for(
                    gse.search_public(acc0["session_str"], q, 30, _acc=acc0, pool=pool,
                                      already_claimed=True), timeout=40
                )
            except Exception as e:
                log.warning("find_contact op=%d нативный поиск q=%r: %s", op_id, q, e)
                continue
            for r in (res.get("results") or []):
                if r.get("type") != "user":
                    continue
                un = (r.get("username") or "")
                rec = {"username": un, "user_id": r.get("id"),
                       "name": r.get("title") or "", "premium": False}
                # Релевантно: username начинается с префикса ИЛИ имя совпало.
                if un.lower().startswith(prefix.lower()) or contact_finder.name_matches(rec["name"], name):
                    is_match = _record(rec)
                    await _log(
                        "@" + un if un else str(rec["user_id"]),
                        "ok" if is_match else "info",
                        ("🎯 совпадение имени: " if is_match else "🌐 нативный поиск: ")
                        + f"{rec['name']} (@{un or '—'})",
                    )

        if matches:
            # Нативный проход уже нашёл — перебор не нужен.
            return _find_contact_summary(name, prefix, matches, found_all,
                                         checked=0, total_planned=0, native_only=True)

        # ── Проход 2: перебор @prefix+цифры ──────────────────────────────────────
        all_cands = list(contact_finder.iter_candidates(prefix, digits, cap=10 ** digits))
        cands = all_cands[offset: offset + contact_finder.MAX_CANDIDATES_PER_RUN]
        total_remaining = len(all_cands) - offset
        await _safe_execute(
            pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2",
            len(cands), op_id,
        )

        # Клиент на текущий аккаунт; ротация на следующий при FloodWait.
        state = {"idx": 0, "client": None}

        async def _ensure_client():
            if state["client"] is None:
                acc = dict(accounts[state["idx"]])
                state["client"] = await account_manager.connect_client(
                    acc["session_str"], acc, "resolve")
            return state["client"]

        async def _drop_client():
            if state["client"] is not None:
                try:
                    await state["client"].disconnect()
                except Exception:
                    pass
                state["client"] = None

        async def _resolve(uname: str) -> dict:
            try:
                client = await _ensure_client()
            except Exception as e:
                # Аккаунт не подключился — сигналим как FloodWait-подобный откат,
                # чтобы hunt ротировал на следующий аккаунт, а не считал проверенным.
                await _drop_client()
                return {"username": uname, "exists": False, "user_id": None,
                        "name": "", "premium": False, "flood_wait": 1,
                        "error": f"connect:{str(e)[:60]}"}
            return await contact_finder.resolve_on_client(client, uname)

        _progress = {"n": 0}

        async def _on_result(rec: dict) -> None:
            _record(rec)
            await _log("@" + (rec.get("username") or ""), "info",
                       f"👤 существует: {rec.get('name') or '—'} (@{rec.get('username') or '—'})")

        async def _backoff(sec: int) -> None:
            # FloodWait/сбой на текущем аккаунте → отключаем и ротируем на следующий.
            await _drop_client()
            state["idx"] = (state["idx"] + 1) % len(accounts)
            await asyncio.sleep(min(int(sec) or 1, 8))

        async def _cancelled() -> bool:
            return await _is_cancelled(pool, op_id)

        # Пейсинг: перебор username безопаснее инвайта, но не «в лоб» — 1.2с между
        # резолвами держит нас далеко от лимитов; матч останавливает перебор.
        result = await contact_finder.hunt(
            candidates=cands, target_name=name, resolve=_resolve,
            pace_s=1.2, flood_backoff_cb=_backoff, is_cancelled=_cancelled,
            on_result=_on_result, stop_on_match=True,
        )
        await _drop_client()

        checked = result["checked"]
        await _safe_execute(
            pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
            min(checked, len(cands)), op_id,
        )
        return _find_contact_summary(
            name, prefix, matches, found_all,
            checked=checked, total_planned=total_remaining,
            next_offset=offset + len(cands) if (len(cands) < total_remaining and not matches) else None,
            cancelled=result.get("cancelled", False),
        )
    finally:
        await release_accounts(used_acc_ids)


def _find_contact_summary(name, prefix, matches, found_all, *, checked, total_planned,
                          next_offset=None, native_only=False, cancelled=False) -> dict:
    """Собрать честный человекочитаемый итог поиска контакта."""
    def _line(rec):
        un = rec.get("username") or "—"
        link = f"https://t.me/{un}" if un != "—" else ""
        nm = rec.get("name") or "—"
        return f"• {nm} — @{un}" + (f" · {link}" if link else "")

    if matches:
        head = f"🎯 Нашёл {len(matches)} совпадение(й) по имени «{name}»:"
        body = "\n".join(_line(m) for m in matches[:20])
        tail = "" if native_only else f"\nПроверено вариантов: {checked}."
        return {"status": "done", "found": len(matches),
                "summary": f"{head}\n{body}{tail}"}

    parts = [f"😕 Точного совпадения имени «{name}» не найдено."]
    if found_all:
        parts.append(f"Существующих @{prefix}*-юзернеймов найдено: {len(found_all)} "
                     "(имя не совпало) — см. лог операции.")
    if cancelled:
        parts.append("Операция отменена.")
    if next_offset is not None:
        parts.append(f"Проверено {checked} из {total_planned}. Остаток НЕ потерян — "
                     f"запустите поиск ещё раз для продолжения (offset={next_offset}).")
    elif not native_only:
        parts.append(f"Проверено вариантов: {checked}.")
    return {"status": "done", "found": 0, "summary": "\n".join(parts)}


async def _exec_bulk_leave(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Выйти из списка каналов/групп несколькими аккаунтами."""
    from services import account_manager
    from services.flood_engine import gaussian_delay, recommended_delay

    channels = params.get("channels", [])
    account_ids = [int(i) for i in (params.get("account_ids") or [])]

    if not channels:
        return {
            "status": "done",
            "ok": 0,
            "failed": 0,
            "skipped_accounts": 0,
            "failed_channels": [],
            "summary": "Список каналов пуст — нечего выполнять.",
        }

    accounts_raw = await resource_selector.select_all_active(
        pool,
        owner_id,
        include_ids=account_ids or None,
        action_type="leave",
        respect_daily_budget=True,  # долговечность: щадим выжатые аккаунты
    )
    accounts = await _claim_available_accounts(op_id, accounts_raw, owner_id)
    used_acc_ids = [int(a["id"]) for a in accounts]

    if not accounts:
        return {
            "status": "requeue",
            "summary": "⏳ Bulk Leave: флот занят другими операциями или исчерпал суточный лимит действий — операция в очереди",
        }

    ok_count = 0
    fail_count = 0
    step = 0
    skipped_by_limit = 0
    # Отдельно от лимита: аккаунты, чей суточный счёт не прочитался (другая
    # причина пропуска, и владелец обязан её видеть).
    skipped_unknown_limit = 0
    _limit_cut = 0  # целей, не отработанных из-за дневного лимита
    failed_channels: list[str] = []
    delay_mode = params.get("delay_mode", "smart")
    proxy_mode = params.get("proxy_mode", "bound")
    _LEAVE_DAY_LIMITS = {"fast": 25, "normal": 20, "slow": 10, "smart": 15}
    day_limit = _LEAVE_DAY_LIMITS.get(delay_mode, 15)

    await _safe_execute(
            pool,
        "UPDATE operation_queue SET total_items=$1 WHERE id=$2",
        len(channels) * len(accounts), op_id,
    )

    # Идемпотентность повтора — зеркало того, что давно сделано в bulk_join.
    # Операция перезапускается целиком: после сетевой ошибки (_maybe_requeue),
    # после сброса зависшей сторожем, после перезапуска контейнера. Без этой
    # выборки каждый перезапуск снова выходил из каналов, которые аккаунт уже
    # покинул, и дело не только в лишнем вызове: дневной лимит выходов
    # (leaves_today ниже) считается ПО ТОМУ ЖЕ журналу operation_audit, поэтому
    # повторные строки выжигали суточный бюджет аккаунта на уже сделанной
    # работе — следующая операция упиралась в лимит на пустом месте.
    #
    # Ключ составной: цель отрабатывает КАЖДЫЙ аккаунт операции (цикл
    # accounts × channels), и закрывать канал целиком из-за одного аккаунта
    # значит не вывести из него остальные.
    _budget_left_by_acc = await _budget_remaining(pool, [int(a["id"]) for a in accounts])
    _already_left = await completed_account_targets(pool, op_id, "leave")
    if _already_left:
        log.info(
            "bulk_leave op=%d: повтор прогона, пропускаю %d уже выполненных пар "
            "(аккаунт, канал)", op_id, len(_already_left),
        )

    for acc_idx, acc in enumerate(accounts):
        if proxy_mode == "relay":
            acc_dict = {**dict(acc), "proxy_url": None, "enforce_proxy": False}
        else:
            acc_dict = dict(acc)
        try:
            leaves_today = await pool.fetchval(
                "SELECT COUNT(*) FROM operation_audit "
                # 'ok' пишут накрутки (boost_subscribers) — это те же leave.
                "WHERE account_id=$1 AND action='leave' AND result IN ('success', 'ok') "
                "AND occurred_at > NOW() - INTERVAL '24 hours'",
                acc["id"],
            )
        except Exception:
            # Тот же выбор, что у bulk_join: неизвестный счёт считаем
            # исчерпанным. Ноль здесь читался как «ничего не делали», и
            # дневная норма начиналась заново — то есть лимит, который и
            # существует против бана, на прогон выключался.
            log.error('bulk_leave: счёт leave за сутки НЕ ПРОЧИТАН acc=%s — '
                      'аккаунт пропущен, чтобы не выдать ему норму заново',
                      acc.get('id'), exc_info=True)
            _reliability_metric('infragram_daily_limit_read_failures_total',
                                where='leave')
            skipped_unknown_limit += 1
            continue
        if (leaves_today or 0) >= day_limit:
            log.info(
                "bulk_leave: аккаунт %s достиг дневного лимита leave (%d), пропуск",
                acc_dict.get("phone"),
                day_limit,
            )
            skipped_by_limit += 1
            continue
        # Риск-пульс (Волна S/1B, fail-open): карантинный аккаунт не трогаем.
        if await _infra_mem.is_account_quarantined(pool, acc["id"]):
            log.info(
                "bulk_leave: аккаунт %s в карантине (недавнее ограничение), пропуск",
                acc_dict.get("phone"),
            )
            skipped_by_limit += 1
            continue
        _done_today = int(leaves_today or 0)
        # Общий суточный бюджет риск-действий (account_budget) тоже держим по
        # ходу: на старте аккаунт с остатком 1 проходит отбор. Бюджет считает
        # каждую попытку (и неудачную — это тоже запрос к Telegram).
        _budget_left = _budget_left_by_acc.get(int(acc["id"]))
        for i, channel in enumerate(channels):
            # Пара уже отработана прошлым прогоном. Считаем её успешной:
            # работа сделана, и отчёт обязан это отражать, иначе владелец
            # увидит «выполнено 12 из 50» на доведённой операции.
            if (int(acc["id"]), str(channel)) in _already_left:
                ok_count += 1
                step += 1
                await _safe_execute(
                    pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                    op_id,
                    log_ctx=f"[bulk_leave_skip_done op={op_id}]",
                )
                continue
            # Дневной лимит держим ВНУТРИ прогона. Раньше leaves_today сверялся
            # только перед первой целью аккаунта, после чего аккаунт отрабатывал
            # ВЕСЬ список: лимит 12 при 50 целях давал 50 действий.
            if _done_today >= day_limit or (
                    _budget_left is not None and _budget_left <= 0):
                _limit_cut += 1
                continue
            if await _is_cancelled(pool, op_id):
                await release_accounts(used_acc_ids)
                return {
                    "status": "cancelled",
                    "ok": ok_count,
                    "failed": fail_count,
                    "skipped_accounts": skipped_by_limit,
                    "failed_channels": failed_channels[:50],
                    "summary": f"Отменено. Вышли: {ok_count}, ошибок: {fail_count}",
                }
            step += 1
            if _budget_left is not None:
                _budget_left -= 1
            t0 = time.monotonic()
            flood_wait = 0
            try:
                res = await account_manager.leave_channel(
                    acc["session_str"], channel, _acc=acc_dict
                )
                # Proxy error → do NOT retry with different IP (causes auth key collision).
                if res.get("proxy_error") and proxy_mode == "bound":
                    _logmsg, _usermsg = _proxy_skip_reason(acc)
                    log.warning("bulk_leave: acc=%s %s", acc_dict.get("phone", "?"), _logmsg)
                    await _journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id)"
                        " VALUES($1,$2,$3,'error',$4,$5)",
                        op_id, step, str(channel), _usermsg, int(acc["id"]),
                        log_ctx=f"[bulk_leave_proxy_skip op={op_id}]",
                    )
                    break  # stop all remaining channels for this account
                if not res.get("ok"):
                    raise Exception(res.get("error") or f"leave_channel failed for {channel}")
                ok_count += 1
                dur_ms = int((time.monotonic() - t0) * 1000)
                await _journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id) "
                    "VALUES($1,$2,$3,'ok','left',$4)",
                    op_id,
                    step,
                    str(channel),
                    int(acc["id"]),
                    log_ctx=f" [bulk_leave op={op_id}]",
                )
                await pool.execute(
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                    op_id,
                )
                _done_today += 1
                await _audit(
                    pool,
                    owner_id,
                    "leave",
                    "success",
                    operation_id=op_id,
                    account_id=acc["id"],
                    target=str(channel),
                    duration_ms=dur_ms,
                )
                try:
                    from services.flood_engine import record_success

                    await record_success(acc["id"], "leave")
                except Exception:
                    log_exc_swallow(
                        log,
                        f"Сбой записи успешного leave в flood_engine для аккаунта {acc['id']}",
                    )
                _infra_mem.record_account_op(
                    acc["id"], "leave", success=True, duration_s=dur_ms / 1000
                )
            except Exception as e:
                fail_count += 1
                err_str = str(e)[:200]
                flood_wait = extract_flood_wait(e, err_str)
                ch_str = str(channel)
                if ch_str not in failed_channels:
                    failed_channels.append(ch_str)
                _infra_mem.record_account_op(
                    acc["id"], "leave", success=False, error=err_str[:100]
                )
                if flood_wait:
                    try:
                        from services.flood_engine import record_flood

                        await record_flood(pool, acc["id"], flood_wait, "leave", op_id)
                    except Exception:
                        log_exc_swallow(
                            log,
                            f"Сбой записи flood в flood_engine для аккаунта {acc['id']}",
                        )
                else:
                    log.warning(
                        "op_worker bulk_leave: channel=%s acc=%s error: %s",
                        channel,
                        acc_dict.get("phone"),
                        err_str,
                    )
                await _journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id) "
                    "VALUES($1,$2,$3,'error',$4,$5)",
                    op_id,
                    step,
                    str(channel),
                    err_str,
                    int(acc["id"]),
                )
                await _safe_execute(
                        pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                    op_id,
                )
                await _audit(
                    pool,
                    owner_id,
                    "leave",
                    "flood_wait" if flood_wait else "error",
                    operation_id=op_id,
                    account_id=acc["id"],
                    target=str(channel),
                    error_msg=err_str,
                    flood_wait_s=flood_wait or None,
                )
            # Apply pacing based on delay_mode from params
            chaos = session_simulator.chaos_factor()
            # Ночной режим — по ЛОКАЛЬНОМУ времени аккаунта (гео прокси), а не сервера.
            tod = geo_tempo.local_factor(acc.get("geo_country"), account_id=acc["id"])
            if delay_mode == "fast":
                pause = gaussian_delay(67.5 * chaos, minimum=25.0, maximum=120.0)
            elif delay_mode == "normal":
                pause = gaussian_delay(52.5 * chaos * tod, minimum=20.0, maximum=120.0)
            elif delay_mode == "slow":
                pause = gaussian_delay(90.0 * chaos * tod, minimum=35.0, maximum=180.0)
            else:  # smart — адаптивный с cooldown каждые 5
                if i % 5 == 4:
                    pause = gaussian_delay(180.0 * chaos, minimum=90.0, maximum=300.0)
                else:
                    pause = gaussian_delay(67.5 * chaos, minimum=25.0, maximum=120.0)
                pause *= tod
            pause = max(pause, recommended_delay(acc["id"], "leave"))
            if flood_wait:
                pause = max(
                    pause,
                    gaussian_delay(
                        float(flood_wait) + 20.0,
                        minimum=float(flood_wait) + 5.0,
                        maximum=float(flood_wait) + 45.0,
                    ),
                )
            # Паузу, назначенную Telegram, прогон имеет право пересидеть только
            # до `_FLOOD_INLINE_MAX_S` — этот потолок согласован со сторожем
            # застоя (`_inline_pause_cap`). Длинный флуд пересиживался тут сырым
            # `asyncio.sleep` на всю назначенную длину: отмена владельца не
            # замечалась (она доходит опросом на витке цикла), слот и
            # арендованные аккаунты держались час и больше, а `done_items` при
            # этом не двигался — то есть прогон снимался как застойный за
            # соблюдение собственного анти-бан темпа, с расходом бюджета
            # живучести.
            #
            # Укоротить паузу нельзя: штраф назначил Telegram, и действие в
            # этом классе стоит аккаунта, а не задержки. Поэтому у аккаунта
            # заканчиваются остальные каналы — штраф уже записан в
            # flood_engine, пейсинг и карантин его учтут, а остальной флот
            # продолжает работу. Так же поступает ветка PEER_FLOOD выше.
            if pause > _FLOOD_INLINE_MAX_S:
                log.warning(
                    "op_worker bulk_leave: пауза Telegram %.0fс длиннее допустимой "
                    "%dс — аккаунт %s заканчивает на этом прогоне, остальной флот "
                    "продолжает", pause, _FLOOD_INLINE_MAX_S, acc_dict.get("phone"),
                )
                _reliability_metric("infragram_long_flood_stops_total", where="bulk_leave")
                break
            await _pause_watching_for_cancel(pool, op_id, pause, "bulk_leave_pace")

        # Пауза при смене аккаунта — защита от account-hopping detection
        if acc_idx < len(accounts) - 1:
            await session_simulator.between_accounts_pause(acc_idx)

    await release_accounts(used_acc_ids)
    parts = [f"Вышли: {ok_count}", f"ошибок: {fail_count}"]
    if skipped_by_limit:
        parts.append(f"пропущено (лимит): {skipped_by_limit}")
    if skipped_unknown_limit:
        parts.append(
            f"пропущено (счёт за сутки не прочитан): {skipped_unknown_limit}")
    if _limit_cut:
        parts.append(f"не выполнено из-за дневного лимита: {_limit_cut}")
    return {
        "status": "done",
        "ok": ok_count,
        "failed": fail_count,
        "skipped_accounts": skipped_by_limit + skipped_unknown_limit,
        "failed_channels": failed_channels[:50],
        "summary": ", ".join(parts),
    }


_MIN_ACCOUNT_AGE_DAYS = 14  # минимальный возраст аккаунта в системе для bulk-операций
_MIN_TRUST_SCORE = 0.35  # минимальный trust_score для создания каналов
_MAX_CHANNELS_PER_DAY = 2  # максимум каналов в сутки с одного аккаунта

_BULK_PACING_PRESETS: dict[str, dict] = {
    "safe":   {"item_delay": (90, 150), "cooldown_every": 5, "cooldown_delay": (300, 600)},
    "medium": {"item_delay": (45, 90),  "cooldown_every": 5, "cooldown_delay": (120, 300)},
    "fast":   {"item_delay": (30, 60),  "cooldown_every": 5, "cooldown_delay": (120, 300)},
    "turbo":  {"item_delay": (45, 90),  "cooldown_every": 3, "cooldown_delay": (180, 360)},
}


async def _owner_factory_selection_notice(pool, owner_id, account_ids) -> tuple[str, bool]:
    """Explain only observed owner-fleet restrictions, not scheduler guesses."""
    from services import account_clearance as _clear

    explanation = await _clear.explain_unavailable(
        pool, owner_id, _clear.OP_CREATE, account_ids, distinguish_unconfirmed=True)
    if explanation is None:
        return "Не удалось проверить состояние выбранных аккаунтов.", False
    if explanation:
        return explanation, True
    return "Не удалось подобрать аккаунты для этого запуска. Занятость не подтверждена.", True


_FACTORY_UNCONFIRMED_LEASE_WAIT = (
    "Ожидаем подтверждения доступа к выбранным сессиям. План сохранён."
)


_PRIVATE_FACTORY_ADMISSION_UNCONFIRMED = (
    "Проверка выбранных аккаунтов временно недоступна. План сохранён."
)


def _private_factory_admission_unconfirmed() -> dict:
    return {"status": "requeue", "factory_unconfirmed": True,
            "reason": _PRIVATE_FACTORY_ADMISSION_UNCONFIRMED}


async def _factory_profile_receipt(pool, owner_id, op_id, slot, bot_id, token, profile, stored):
    """A profile failure must never turn an already created bot into a new create."""
    from services.factory_bot_profile import apply_factory_bot_profile

    if stored:
        try:
            warnings = await apply_factory_bot_profile(pool, owner_id, bot_id, token, profile, slot)
        except Exception:
            warnings = ["Не удалось подтвердить оформление бота"]
    else:
        warnings = ["Бот создан, но не подтверждён в вашем каталоге; оформление не применено"]
    if warnings:
        await _journal_write(pool,
            "INSERT INTO operation_log(op_id,step_num,target,status,message) VALUES($1,$2,$3,'info',$4)",
            op_id, int(slot), "Оформление бота", "; ".join(warnings))
    return len(warnings)


async def _write_strike_history(
    pool: "asyncpg.Pool", op_id: int, owner_id: int, reason, preset, r
) -> bool:
    """Записать итог удара в `strike_history` — с повтором и без молчания.

    ЭТО НЕ ТОЛЬКО ОТЧЁТ. Та же таблица — единственный источник для
    `strike_engine.is_strike_allowed`: гейт смотрит, не бита ли цель за
    последние часы, и не пускает повторный удар (детекшн-паттерн и лишний
    износ живых аккаунтов). Потерянная строка выключает этот интервал для
    конкретной цели: следующий заход по ней пройдёт как первый. Прежде сбой
    уходил в `warning` как «не видно в History tab» — то есть последствие
    выглядело косметическим.

    Одна повторная попытка здесь же: типовая причина мгновенная (занятый пул,
    рестарт базы на деплое). Вставка не условная, поэтому повтор после
    потерянного подтверждения может оставить вторую строку истории — в
    History tab это лишняя запись, а гейт смотрит EXISTS, и ему она не врёт.
    Лишняя строка дешевле выключенного интервала.

    Не бросает: удар уже сделан, и терять операцию из-за записи нельзя.
    """
    last: Exception | None = None
    for _attempt in (1, 2):
        try:
            await pool.execute(
                """INSERT INTO strike_history(
                       owner_id, target, reason, preset,
                       accounts_used, peer_reported, msgs_reported, msgs_fetched,
                       pinned_reported, admins_reported, network_nodes, network_reports,
                       blocked, verified_down, duration_s, abuse_form_ok,
                       spambot_escalation,
                       accounts_ok, accounts_flood, accounts_banned, accounts_failed,
                       infra_domains, infra_apwg_sent, infra_registrar_sent)
                   VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,
                          $18,$19,$20,$21,$22,$23,$24)""",
                owner_id,
                r.target,
                reason,
                preset or None,
                r.unique_accounts,
                r.peer_reported,
                r.msgs_reported,
                getattr(r, "msgs_fetched", 0),
                r.pinned_reported,
                r.admins_reported,
                r.network_nodes,
                r.network_reports,
                r.blocked,
                r.verified_down,
                r.duration_s,
                r.abuse_form_ok,
                r.spambot_escalation,
                getattr(r, "accounts_ok", 0),
                getattr(r, "accounts_flood", 0),
                getattr(r, "accounts_banned", 0),
                getattr(r, "accounts_failed", 0),
                len(getattr(r, "infra_domains", []) or []),
                getattr(r, "infra_apwg_sent", 0),
                getattr(r, "infra_registrar_sent", 0),
            )
            return True
        except Exception as e:
            last = e
            if _attempt == 1:
                await asyncio.sleep(_JOURNAL_READ_RETRY_DELAY_S)
    log.error(
        "_exec_strike op=%d: история удара НЕ ЗАПИСАНА target=%s (%s) — интервал "
        "повтора эту цель не увидит, и следующий заход по ней пройдёт как первый",
        op_id, getattr(r, "target", "?"), last,
    )
    _reliability_metric("infragram_strike_history_write_failures_total")
    return False


# Разбег между стартами ботов сетевой рассылки: одновременный залп по Telegram
# с десятков токенов — верный способ собрать 429 на всех сразу.
_NB_BOT_START_DELAY_S = 2.0


async def _stop_broadcasts(pool: asyncpg.Pool, op_id: int, owner_id: int) -> None:
    """Use the same durable owner and operation link as the owner stop."""
    await _obus_reg.stop_linked_broadcasts(pool, op_id, owner_id)


async def _await_network_broadcasts(
    pool: asyncpg.Pool, op_id: int, owner_id: int, broadcast_ids: list, total_users: int,
) -> dict:
    """Сопроводить рассылки сетевого залпа до конца, отражая их ход в операции.

    Одиночная рассылка так и делает, и в докстринге `_await_broadcast`
    написано, почему это важно. Сетевая — не делала: исполнитель заводил задачи
    по всем ботам, писал `done_items = total_items = число запущенных ботов` и
    возвращал `done`. Операция закрывалась словами «📢 Сетевая рассылка
    запущена, получателей: 40 000» в ту же секунду, когда не ушло ещё ни одного
    сообщения: бот с номером N в этот момент даже не вышел из разбега
    (`order * 2s`). Те же три следствия, и все три видит владелец:

      * счётчик врал — «100%» означало «задачи созданы», а не «доставлено», и
        `_progress_monitor` рассылал по нему бодрые отчёты;
      * остановить сетевую рассылку было нельзя вовсе: отмена операции
        доставала рассылки только пока шёл цикл запуска (секунды), а дальше
        операция уже терминальна, и сообщения уходили до конца — при том что
        именно сетевая рассылка бьёт по ВСЕЙ аудитории сети ботов;
      * оборвавшийся залп числился успешным: операция в `done`, поэтому ни
        сторож зависших, ни повтор её не касались, и половина аудитории молча
        оставалась без сообщения.

    Теперь операция живёт столько, сколько идёт залп: `done_items` — реально
    обработанные получатели по всем ботам, отмена останавливает отправку (и в
    процессе, и в базе), а итог операции — настоящий итог залпа. Аккаунтов
    флота эта операция не держит (работа идёт через токены ботов), поэтому её
    длительность никому не стоит ресурса.
    """
    from services import broadcaster

    ids = [int(x) for x in (broadcast_ids or [])]
    total = max(0, int(total_users))
    orphan_polls = 0
    empty_polls = 0
    restarted = False
    sent = failed = 0

    while True:
        rows = await _safe_fetch(
            pool,
            "SELECT id, status, sent_count, failed_count FROM broadcasts "
            "WHERE id = ANY($1::bigint[])",
            ids, log_ctx=f"[await_network op={op_id}]",
        )
        if rows:
            empty_polls = 0
            sent = sum(int(r["sent_count"] or 0) for r in rows)
            failed = sum(int(r["failed_count"] or 0) for r in rows)
            done_items = min(sent + failed, total) if total else sent + failed
            await _safe_execute(
                pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
                done_items, op_id, log_ctx=f"[await_network_progress op={op_id}]",
            )
        else:
            # Пустой ответ — это либо сбой БД (_safe_fetch глотает и отдаёт []),
            # либо рассылок действительно нет. Отличить нельзя, поэтому ждём
            # несколько кругов: блип БД не повод закрыть идущий залп.
            empty_polls += 1
            if empty_polls >= _BROADCAST_ORPHAN_POLLS:
                return {
                    "status": "failed",
                    "ok": sent, "sent": sent, "failed": failed, "total": total,
                    "summary": "⚠️ Записи рассылок не найдены — сопровождение прервано",
                }

        if await _is_cancelled(pool, op_id):
            await _stop_broadcasts(pool, op_id, owner_id)
            return {
                "status": "cancelled",
                "ok": sent, "sent": sent, "failed": failed, "total": total,
                "summary": f"🛑 Сетевая рассылка остановлена: отправлено {sent} из {total}",
            }

        live = [r for r in rows if str(r["status"] or "") not in _BROADCAST_FINAL]
        if rows and not live:
            _by = {}
            for r in rows:
                _st = str(r["status"] or "")
                _by[_st] = _by.get(_st, 0) + 1
            if set(_by) == {"done"}:
                return {
                    "status": "done",
                    "ok": sent, "sent": sent, "failed": failed, "total": total,
                    "bots_started": len(ids),
                    "summary": (f"📢 Сетевая рассылка завершена: доставлено {sent} "
                                f"из {total} по {len(ids)} ботам"),
                }
            _tail = ", ".join(f"{k}: {v}" for k, v in sorted(_by.items()))
            if sent > 0:
                return {
                    "status": "partial",
                    "ok": sent, "sent": sent, "failed": failed, "total": total,
                    "bots_started": len(ids),
                    "summary": (f"📢 Сетевая рассылка завершена частично: доставлено "
                                f"{sent}, не доставлено {failed} из {total} "
                                f"(боты — {_tail})"),
                }
            return {
                "status": "failed",
                "ok": 0, "sent": 0, "failed": failed, "total": total,
                "bots_started": len(ids),
                "summary": (f"⚠️ Сетевая рассылка не выполнена: ни одного сообщения "
                            f"из {total} (боты — {_tail})"),
            }

        # Живая рассылка без задачи в процессе — её уронил рестарт или сбой.
        # Поднимаем теми же данными, которыми это делает старт процесса
        # (`resume_interrupted`): журнал доставок не даст задвоить. Вторая
        # пропажа подряд — признаём обрыв, а не ждём вечно.
        orphans = [int(r["id"]) for r in live if not broadcaster.is_running(int(r["id"]))]
        if orphans:
            orphan_polls += 1
            if orphan_polls >= _BROADCAST_ORPHAN_POLLS:
                if restarted:
                    return {
                        "status": "partial" if sent else "failed",
                        "ok": sent, "sent": sent, "failed": failed, "total": total,
                        "bots_started": len(ids),
                        "summary": (f"⚠️ Сетевая рассылка оборвалась: доставлено {sent} "
                                    f"из {total}. Повтор пропустит уже доставленных."),
                    }
                log.warning(
                    "network_broadcast op=%s: задачи рассылок %s исчезли — поднимаю "
                    "повторно (журнал доставок не даст задвоить)", op_id, orphans[:10],
                )
                restarted = True
                orphan_polls = 0
                await _maintenance_step(
                    f"restart_orphan_broadcasts:{op_id}",
                    lambda: _restart_broadcasts(pool, set(orphans)),
                )
        else:
            orphan_polls = 0

        await asyncio.sleep(_BROADCAST_POLL_S)


async def _restart_broadcasts(pool: asyncpg.Pool, wanted: set) -> None:
    """Поднять задачи указанных рассылок данными из их же строк в БД.

    Читаем тем же запросом, которым это делает старт процесса, чтобы токен,
    сегментный список получателей и кнопки восстанавливались ровно так же: своя
    копия этой логики разошлась бы с ней на первой же правке.
    """
    from services import broadcaster

    rows = await db.get_interrupted_broadcasts(pool)
    started = 0
    for r in rows:
        if int(r["id"]) not in wanted:
            continue
        broadcaster.start(
            pool, None, r["id"], r["token"], r["bot_id"], r["message_text"] or "",
            r.get("photo_file_id"), r.get("target_user_ids"), r.get("buttons"),
            start_delay=started * _NB_BOT_START_DELAY_S, silent=bool(r.get("silent")),
        )
        started += 1


async def _nb_launch(
    pool: asyncpg.Pool, op_id: int, owner_id: int, bot_id: int, token: str,
    text: str, ids: list, buttons, *, subset: bool, order: int,
    params: dict, launched_bc_ids: list, already: set, deferred: list,
) -> bool:
    """Завести и запустить рассылку одного бота сетевой рассылки.

    Возвращает True, если по этому боту рассылка идёт (заведена сейчас или уже
    была заведена прошлым прогоном) — вызывающий засчитывает бота в прогресс.

    Тело было выписано в четырёх ветках сегментов слово в слово, и обе ошибки,
    которые здесь чинятся, жили сразу во всех четырёх копиях.

    `subset` — аудитория этого запуска является ПОДМНОЖЕСТВОМ аудитории бота
    (язык, холодные, потерянные, уникальные). Такой список обязан лечь в
    `target_user_ids`: именно его читает возобновление после рестарта, и без
    него прерванная рассылка по «потерянным за 30 дней» догонялась бы по ВСЕЙ
    аудитории бота. Для полной аудитории, наоборот, оставляем NULL — иначе
    состав подписчиков замораживается на момент запуска.
    """
    from services import broadcaster

    bot_id = int(bot_id)
    if bot_id in already:
        await _safe_execute(
            pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
            op_id, log_ctx=f"[nb_skip op={op_id}]",
        )
        return True

    bc_id = await db.create_broadcast(
        pool, bot_id, text, len(ids), owner_id,
        target_user_ids=(list(ids) if subset else None), buttons=buttons,
    )
    if not bc_id:
        log.error(
            "network_broadcast op=%d: строка рассылки по боту %s не создалась — "
            "бот пропущен, его аудитория сообщения не получит",
            op_id, bot_id,
        )
        deferred.append(bot_id)
        return False

    # ОТМЕТКА ДО ЗАПУСКА. `broadcaster.start` необратим: залп уходит в задачу, и
    # дальше сообщения идут живым людям. Отметка — единственное, чем повторный
    # прогон операции отличается от первого, а повтор здесь норма, не редкость:
    # рабочая ветка едет в прод на каждом пуше, рестарт возвращает операцию в
    # очередь и обнуляет done_items, и исполнитель идёт по списку ботов с
    # начала. Без отметки повтор заводит по этому боту ВТОРУЮ рассылку с новым
    # id, а журнал доставок первой ей не указ — он ведётся по её собственному
    # id. То есть вся аудитория бота получает сообщение второй раз.
    #
    # Дверь стояла и раньше, но была открыта с двух сторон: запись шла ПОСЛЕ
    # запуска (падение процесса в зазоре = лишняя рассылка), а её результат
    # выбрасывался на пол (`_safe_execute` не бросает исключений, он отдаёт
    # 'ERROR' — и его никто не смотрел; блип базы = та же лишняя рассылка).
    #
    # Потерять запуск перестановка не может: строка рассылки уже создана и
    # стоит в 'pending', а ровно эти статусы поднимает `resume_interrupted` на
    # следующем старте процесса (db.get_interrupted_broadcasts). Поэтому
    # «отметили, но не успели запустить» догоняется само, а «запустили, но не
    # отметили» не лечится ничем. Отправить дважды хуже, чем не отправить — то
    # же правило, что у инвайта и кампании ЛС, см. CLAUDE.md.
    _bots = [int(x) for x in (params.get("launched_bot_ids") or [])] + [bot_id]
    _bcs = [int(x) for x in (params.get("launched_bc_ids") or [])] + [int(bc_id)]
    _mark_ok = False
    for _attempt in (1, 2):
        if await _safe_execute(
            pool,
            "UPDATE operation_queue SET params = COALESCE(params, '{}'::jsonb) "
            "|| $1::jsonb WHERE id=$2",
            json.dumps({"launched_bot_ids": _bots, "launched_bc_ids": _bcs}),
            op_id, log_ctx=f"[nb_mark op={op_id} bot={bot_id}]",
        ) != "ERROR":
            _mark_ok = True
            break
    if not _mark_ok:
        log.error(
            "network_broadcast op=%d: бот %s НЕ закреплён за операцией — "
            "рассылка по нему не запускается и снимается. Отправлять, не "
            "запомнив, нельзя: повтор прогона завёл бы вторую рассылку на ту "
            "же аудиторию.", op_id, bot_id,
        )
        _reliability_metric("infragram_network_broadcast_mark_write_failures_total")
        # Снимаем незапущенную строку: иначе её поднимет `resume_interrupted` на
        # следующем старте процесса и рассылка уедет мимо операции.
        await broadcaster.abandon_unstarted(pool, int(bc_id))
        deferred.append(bot_id)
        return False

    params["launched_bot_ids"] = _bots
    params["launched_bc_ids"] = _bcs
    broadcaster.start(
        pool, None, bc_id, token, bot_id, text, None, ids, buttons,
        start_delay=order * _NB_BOT_START_DELAY_S,
    )
    launched_bc_ids.append(int(bc_id))
    already.add(bot_id)
    await _safe_execute(
        pool,
        "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
        op_id, log_ctx=f"[nb_launch op={op_id}]",
    )
    return True


async def _exec_bulk_seo_apply(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Массовое применение AI SEO-предложений по всей сетке каналов.

    Переиспользует ЕДИНУЮ реализацию services.seo_apply.apply_seo_to_channel (та
    же, что инлайн-эндпоинт) — без дублирования. Изоляция сбоев по каналу,
    per-channel лог в operation_log, поддержка отмены.
    """
    from services.seo_apply import apply_seo_to_channel

    channel_ids = [int(x) for x in (params.get("channel_ids") or [])]
    # Jobs created by older clients did not carry fields and could rename a
    # whole network. Only descriptions are safe to mutate in bulk.
    fields = [field for field in (params.get("fields") or ["about"]) if field == "about"]
    if not channel_ids:
        return {"status": "failed", "summary": "⚠️ Нет каналов для применения SEO"}

    total = len(channel_ids)
    await _safe_execute(pool,
        "UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)

    ok_count, fail_count = 0, 0
    for idx, chan_id in enumerate(channel_ids, 1):
        if await _is_cancelled(pool, op_id):
            break
        try:
            res = await apply_seo_to_channel(pool, owner_id, chan_id, fields)
        except Exception as exc:
            log.warning("bulk_seo_apply op=%d chan=%s: %s", op_id, chan_id, exc)
            res = {"ok": False, "error": str(exc)[:200]}
        if res.get("ok"):
            ok_count += 1
            applied = ", ".join((res.get("applied") or {}).keys()) or "без изменений"
            await _journal_done(
                pool, op_id, idx, f"ch#{chan_id}", ("SEO: " + applied)[:200])
        else:
            fail_count += 1
            await _journal_write(pool,
                "INSERT INTO operation_log(op_id, step_num, target, status, message) "
                "VALUES($1,$2,$3,'error',$4)",
                op_id, idx, f"ch#{chan_id}", (res.get("error") or "не удалось")[:200])
        await _safe_execute(pool,
            "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
        if idx < total:
            await asyncio.sleep(2.0)

    summary = (f"🔍 SEO по сетке: применено {ok_count}/{total}"
               + (f"\n⚠️ Ошибок: {fail_count}" if fail_count else ""))
    return {"status": "done", "ok": ok_count, "failed": fail_count, "summary": summary}


async def _exec_group_import_all(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Импорт групп со всех аккаунтов пользователя в managed_channels."""
    from services import account_manager
    from database.db import add_managed_channels

    account_ids = [int(x) for x in (params.get("account_ids") or [])]
    if account_ids:
        rows = await resource_selector.select_all_active(
            pool, owner_id, include_ids=account_ids, min_trust_score=0.0)
    else:
        rows = await resource_selector.select_all_active(
            pool, owner_id, min_trust_score=0.0)
    accounts = [dict(r) for r in rows]
    if not accounts:
        return {"status": "failed", "reason": "Нет активных аккаунтов"}

    # Отказной захват: каждый аккаунт работает своей живой сессией. Без захвата
    # он мог параллельно вести другую операцию → две сессии на одном auth-key.
    claimed_ids = await try_claim_accounts([int(a["id"]) for a in accounts])
    if not claimed_ids:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другой операцией — попробуйте позже"}
    _busy = len(accounts) - len(claimed_ids)
    accounts = [a for a in accounts if int(a["id"]) in set(claimed_ids)]

    try:

        total_imported = 0
        total_disabled = 0
        total_foreign = 0  # группы, где аккаунт лишь участник — чужие, не тянем
        errors: list[str] = []
        n = len(accounts)
        await _safe_execute(
                pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", n, op_id)

        for idx, acc in enumerate(accounts):
            if await _is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "imported": total_imported,
                    "summary": f"Отменено. Импортировано: {total_imported}",
                }
            try:
                dialogs = await account_manager.get_dialogs(acc["session_str"], limit=200, _acc=acc) or []
                typed = [
                    d for d in dialogs
                    if d.get("type") in ("megagroup", "supergroup", "group", "chat", "gigagroup")
                ]
                # «Моя инфраструктура» = группы, где аккаунт создатель или админ.
                groups = [d for d in typed if d.get("is_admin") or d.get("is_creator")]
                total_foreign += len(typed) - len(groups)
                if groups:
                    # add_managed_channels — НЕ upsert_managed_channels(): get_dialogs(limit=200)
                    # отдаёт максимум 200 ДИАЛОГОВ (не 200 групп), поэтому groups — частичный
                    # срез при >200 диалогов у аккаунта. upsert_managed_channels() удалила бы
                    # ВСЕ ранее сохранённые каналы/группы аккаунта перед вставкой этого среза.
                    imported = await add_managed_channels(pool, owner_id, acc["id"], groups)
                    total_imported += imported
                    total_disabled += len(groups) - imported
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("_exec_group_import_all acc=%s: %s", acc.get("id"), exc)
                acc_label = acc.get("first_name") or acc.get("phone") or str(acc["id"])
                errors.append(f"• {acc_label}: {str(exc)[:60]}")

            await _safe_execute(
                    pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            if idx < n - 1:
                await asyncio.sleep(2)

        err_hint = f"\n⚠️ Ошибок по аккаунтам: {len(errors)}" if errors else ""
        foreign_hint = f"\n🚫 Пропущено чужих (только участник): {total_foreign}" if total_foreign else ""
        disabled_hint = f"\nОтключены в Infragram: {total_disabled}" if total_disabled else ""
        return {
            "status": "done",
            "imported": total_imported,
            "disabled_skipped": total_disabled,
            "foreign_skipped": total_foreign,
            "accounts": n,
            "summary": f"📥 Импорт групп: {total_imported} групп из {n} аккаунтов{foreign_hint}{disabled_hint}{err_hint}",
        }
    finally:
        await release_accounts(claimed_ids)


# Суточный потолок объявлений в группы с ОДНОГО аккаунта. Раньше его не было
# вовсе: объявление уходило во ВСЕ группы аккаунта подряд с паузой в три
# секунды — сотня одинаковых постов за пять минут, то есть ровно та
# сигнатура, за которую Telegram ставит флуд и спам-флаг, а админы групп
# банят. Темп и потолок — как у живого человека, который рекламирует себя.
GROUP_ANNOUNCE_DAILY_CAP = 30
GROUP_ANNOUNCE_DAILY_CAP_MAX = 80
GROUP_ANNOUNCE_GAP_S = (25.0, 60.0)
_GA_SENDING = "отправляется"


def _health_check_parallel() -> int:
    """Сколько РАЗНЫХ выходов в сеть проверка здоровья держит одновременно."""
    return _int_env("CHECK_HEALTH_PARALLEL", 8, 1, 32)


def _health_check_lanes(accounts: list[dict]) -> "dict[str, collections.deque]":
    """Разложить аккаунты по выходам в сеть: {выход: deque[(индекс, аккаунт)]}.

    Выход — прокси аккаунта (по адресу, а не по id: два id могут вести на один
    и тот же прокси), а без прокси — общий выход сервера. Внутри полосы
    аккаунты идут строго по одному и в исходном порядке; параллелятся только
    полосы. Порядок полос — по первому появлению, чтобы проверка шла от
    начала списка, как раньше.
    """
    lanes: dict[str, collections.deque] = {}
    for idx, acc in enumerate(accounts):
        key = (acc.get("proxy_url") or "").strip() or "__direct__"
        lanes.setdefault(key, collections.deque()).append((idx, acc))
    return lanes


# Full-owner health history feeds fleet charts, but is not verdict evidence.
# Bound its pool acquisition and SQL together so unrelated history locks
# don't keep an already-completed account check running.
_MANUAL_HEALTH_SNAPSHOT_BUDGET_S = 2.0


_HEALTH_PROBE_ADMISSION = """
WITH attempt AS MATERIALIZED (
    SELECT id, params FROM operation_queue
     WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4
       AND op_type='check_accounts_health' AND status='running'
       AND NOT COALESCE(pause_requested,false)
       AND NOT COALESCE(requires_approval,false)
       AND (scheduled_for IS NULL OR scheduled_for <= statement_timestamp())
     FOR UPDATE
), eligible AS MATERIALIZED (
    SELECT a.id FROM attempt o
    CROSS JOIN unnest($5::int[], $6::bigint[], $7::bigint[]) AS expected(id, owner_id, revision)
    JOIN tg_accounts a ON a.id=expected.id
     WHERE a.owner_id=expected.owner_id AND a.health_state_revision=expected.revision
       AND a.op_lease_owner=$3 AND a.op_lease_until > clock_timestamp()
       AND NOT (COALESCE(o.params->'stopped_account_ids','[]'::jsonb) @> jsonb_build_array(a.id::bigint))
       AND NOT (COALESCE(o.params->'stopped_account_ids','[]'::jsonb) @> jsonb_build_array(a.id::text))
     ORDER BY a.id
     FOR SHARE OF a
), opened AS (
    UPDATE operation_queue q
       SET total_items=(SELECT count(*) FROM eligible), done_items=0
      FROM attempt o WHERE q.id=o.id
    RETURNING q.id
)
SELECT EXISTS(SELECT 1 FROM opened) AS attempt_intact,
       ARRAY(SELECT id FROM eligible) AS eligible_ids
"""


_HEALTH_PROBE_CURRENT = """
SELECT q.status,
       COALESCE(q.claimed_by=$3 AND q.started_at=$4 AND q.status='running'
          AND NOT COALESCE(q.pause_requested,false)
          AND NOT COALESCE(q.requires_approval,false)
          AND (q.scheduled_for IS NULL OR q.scheduled_for <= statement_timestamp()), false) AS current_attempt,
       EXISTS (
           SELECT 1 FROM tg_accounts a
            LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
            WHERE a.id=$5 AND a.owner_id=$6 AND a.health_state_revision=$7
              AND a.op_lease_owner=$3 AND a.op_lease_until > statement_timestamp()
              AND p.proxy_url IS NOT DISTINCT FROM $8::text
              AND NOT (COALESCE(q.params->'stopped_account_ids','[]'::jsonb) @> jsonb_build_array(a.id::bigint))
              AND NOT (COALESCE(q.params->'stopped_account_ids','[]'::jsonb) @> jsonb_build_array(a.id::text))
              AND (a.owner_id=$2 OR (
                   q.params @> '{"cross_owner":true}'::jsonb
                   AND ($9::boolean OR EXISTS (
                       SELECT 1 FROM platform_admin_sessions s
                        WHERE s.user_id=$2 AND s.expires_at > statement_timestamp()
                   ))
              ))
       ) AS current_account
  FROM operation_queue q WHERE q.id=$1 AND q.owner_id=$2 AND q.op_type='check_accounts_health'
"""


async def _exec_check_accounts_health(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict, *, claimed_at=None
) -> dict:
    """Проверить статус всех (или указанных) аккаунтов через Telethon."""
    from services.account_manager import (
        check_account_status_full,
        should_persist_account_status,
    )
    from database import db as _db
    from services import account_health_verdict as _verdict_store

    account_ids = [int(x) for x in (params.get("account_ids") or [])]
    check_spambot = bool(params.get("check_spambot", True))

    # Включаем device-fingerprint и proxy_url, чтобы проверка статуса шла через
    # привязанный к аккаунту прокси (иначе подключение с серверного IP искажает
    # результат и может триггерить флаги безопасности Telegram).
    _HC_COLS = """
        SELECT a.id, a.owner_id, a.health_state_revision, a.session_str, a.first_name, a.phone, a.username,
               a.device_model, a.system_version, a.app_version,
               a.lang_code, a.system_lang_code,
               a.proxy_id, p.proxy_url, p.geo_country
        FROM tg_accounts a
        LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
    """
    # Минимальный безопасный набор колонок — на случай лага миграции device-полей
    # (app_version/system_lang_code добавлены поздно). Device-fingerprint для
    # проверки статуса не критичен, поэтому фолбэк без него лучше, чем ложное
    # «Нет аккаунтов» (было: _safe_fetch глушил UndefinedColumnError → [] → failed).
    _HC_MIN = """
        SELECT a.id, a.owner_id, a.health_state_revision, a.session_str, a.first_name, a.phone, a.username,
               p.proxy_url
        FROM tg_accounts a
        LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
    """
    # Список id приходит из params, то есть из того, что записала дверь. Проверка
    # здоровья подключается к Telegram РЕАЛЬНОЙ сессией аккаунта, поэтому чужой id
    # в списке — это работа чужой сессией: ответ Telegram про чужой аккаунт,
    # смена его acc_status, возможная деактивация. По умолчанию исполнитель
    # чужие id не берёт, даже если дверь их пропустила.
    #
    # Исключение одно: платформенный срез админа (`?scope=platform` в
    # accounts_check, `{"scope":"platform"}` в accounts_mass). Дверь проверяет
    # права и ставит признак cross_owner — без него owner_id=админ AND id IN(чужие)
    # давало 0 строк и операция падала «0/N» (баг «Проверка 6 аккаунтов — 0/6»).
    # Признак ставится на сервере после проверки прав; тело запроса в params не
    # попадает ни через одну дверь.
    _cross_owner = bool(params.get("cross_owner"))
    permanent_admin = False
    if account_ids and _cross_owner:
        # Cache-backed admin hints cannot grant a lasting exemption. Every
        # temporary grant must still be current in selection, probe and save.
        from bot.utils.subscription import is_permanent_platform_admin

        permanent_admin = is_permanent_platform_admin(owner_id)
        _where = """WHERE a.id = ANY($1::bigint[])
                     AND (a.owner_id=$2 OR $3::boolean OR EXISTS (
                         SELECT 1 FROM platform_admin_sessions s
                          WHERE s.user_id=$2 AND s.expires_at > statement_timestamp()
                     ))"""
        _args = (account_ids, owner_id, permanent_admin)
    elif account_ids:
        _where = "WHERE a.id = ANY($1::bigint[]) AND a.owner_id=$2"
        _args = (account_ids, owner_id)
    else:
        _where = "WHERE a.owner_id=$1"
        _args = (owner_id,)

    async def _select_health_rows(full, minimal):
        try:
            return await pool.fetch(full, *_args)
        except Exception as exc:
            # При отставании миграции device-полей остаётся минимальный набор.
            # Не превращаем вторую ошибку запроса в «Нет аккаунтов».
            log.warning("check_accounts_health: full column set failed (%s), fallback to minimal",
                        type(exc).__name__)
            return await pool.fetch(minimal, *_args)

    rows = None
    selection_error = None
    if account_ids and not _cross_owner:
        _foreign_sql = (
            "SELECT COUNT(*) FROM tg_accounts WHERE id = ANY($1::bigint[]) AND owner_id <> $2"
        )
        # Отказ и собственная выборка используют один снимок БД. Агрегат
        # возвращает строку даже для пустого списка результатов. При смешанном
        # списке данные сессий не читаем до аудита и повторяем обычную выборку
        # после него, чтобы не использовать устаревшие данные владельца.
        _scoped = (
            f"WITH health_owner_scope(foreign_account_count) AS ({_foreign_sql}) "
            "SELECT owned.*, scope.foreign_account_count FROM health_owner_scope scope "
            "LEFT JOIN LATERAL ({select} AND scope.foreign_account_count=0) owned ON TRUE"
        )
        try:
            scoped = await _select_health_rows(
                _scoped.format(select=_HC_COLS + _where), _scoped.format(select=_HC_MIN + _where))
            _foreign = scoped[0]["foreign_account_count"]
            if not _foreign:
                rows = [r for r in scoped if r["id"] is not None]
        except Exception as exc:
            selection_error = exc
            # Даже если обе выборки данных упали, по возможности сохраняем отказ
            # в журнале; запрос считает строки, не возвращая чужие данные.
            try:
                _foreign = await pool.fetchval(_foreign_sql, *_args)
            except Exception:
                _foreign = 0
        if _foreign:
            log.warning(
                "check_accounts_health op=%s owner=%s: в списке %d чужих аккаунтов — отброшены",
                op_id, owner_id, int(_foreign),
            )
            await _db.record_manual_action(
                pool, owner_id, "foreign_accounts_refused",
                target=f"op:{op_id} count:{int(_foreign)}", result="refused",
            )
    try:
        if selection_error is not None:
            raise selection_error
        if rows is None:
            rows = await _select_health_rows(_HC_COLS + _where, _HC_MIN + _where)
    except Exception as exc:
        return {"status": "failed", "reason": f"Ошибка запроса аккаунтов: {_operation_exception_preview(exc)[:100]}"}
    accounts = [dict(r) for r in rows]
    for acc in accounts:
        acc.pop("foreign_account_count", None)
    if not accounts:
        # Тут аккаунтов реально нет (запрос отработал) — либо у владельца их нет,
        # либо переданы чужие id. Не путаем с ошибкой запроса (см. выше).
        return {"status": "failed", "reason": "Нет аккаунтов для проверки"}

    if claimed_at is None:
        return {"status": "failed", "reason": "Не подтверждена попытка проверки аккаунтов"}

    # Захват под живые сессии: без него операция подключала бы аккаунты,
    # которые в этот момент ведут другую операцию или прогрев — две сессии
    # на одном auth-key дают AUTH_KEY_DUPLICATED и убивают сессию.
    # Освобождение — централизованно в finally _run_op_task по op_id.
    candidate_accounts = len(accounts)
    from services.operation_bus import is_ordinary_quick_owner_health
    handoff = _quick_health_handoff.set(is_ordinary_quick_owner_health(params))
    try:
        accounts = await _claim_available_accounts(op_id, accounts, owner_id)
    finally:
        _quick_health_handoff.reset(handoff)
    not_claimed = candidate_accounts - len(accounts)
    lease_receipt = {"candidate_accounts": candidate_accounts, "not_claimed": not_claimed}
    if not accounts:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другими операциями — попробуйте позже"}

    # Общая дверь распределяет аренду и доли. Прежде чем использовать
    # снимок сессии, подтверждаем его владельца, ревизию и живую аренду
    # вместе со сбросом прогресса. Это также проверяет присоединённые доли,
    # для которых сама дверь не делает запроса аренды. Блокировки живут только
    # в запросе: проверка не обещает отозвать уже допущенное подключение.
    try:
        opened = await pool.fetchrow(
            _HEALTH_PROBE_ADMISSION, op_id, owner_id, _WORKER_ID, claimed_at,
            [a["id"] for a in accounts], [a["owner_id"] for a in accounts],
            [a["health_state_revision"] for a in accounts], timeout=3.0,
        )
    except Exception as exc:
        log.warning("check_accounts_health: cannot confirm probe admission (%s)", type(exc).__name__)
        return {"status": "partial", "ok": 0, "failed": 0,
                "summary": "Не удалось подтвердить условия проверки аккаунтов",
                "reason": "Не удалось подтвердить условия проверки аккаунтов"}
    if not opened["attempt_intact"]:
        await _verdict_store.settle_deferred_intent(pool, op_id, owner_id, _WORKER_ID, claimed_at)
        return {"status": "partial", "ok": 0, "failed": 0,
                "summary": "Попытка проверки не подтверждена",
                "reason": "Попытка проверки не подтверждена"}

    admitted = set(opened["eligible_ids"])
    n_rejected = len(accounts) - len(admitted)
    accounts = [a for a in accounts if a["id"] in admitted]
    n = len(accounts)
    status_counts: dict[str, int] = {"superseded": n_rejected} if n_rejected else {}
    deactivated = 0
    reactivated = 0
    errors = 0
    # Несостоявшиеся проверки не меняют состояние плиток.
    superseded = n_rejected
    unchanged = n_rejected + not_claimed
    save_unavailable = 0
    # Разбивка спам-блока на временный/вечный (из spambot-ответа), чтобы
    # результат проверки показывал их раздельно — как отдельные счётчики/папки
    # «Временный/Вечный спамблок» в панели. Общий status остаётся 'spamblock'.
    spamblock_temp = 0
    spamblock_perm = 0

    # Читаемые подписи статусов — используются и для per-account лога (секция
    # «📋 Лог» в деталях операции), и для итоговой сводки ниже. Порядок ключей —
    # порядок в итоге: от здоровых к проблемным, ошибки проверки в конце.
    _STATUS_LABELS = {
        "active": "✅ активен",
        # Проверка без @SpamBot: видно только, что сессия
        # жива. Звать это «активен» нельзя — спам-блок и заморозку так не видно.
        "alive_unchecked": "🟢 сессия жива (ограничения не проверялись)",
        "spamblock": "🚫 спам-блок",
        "frozen": "🧊 заморожен (снимается только апелляцией)",
        "cooldown": "⏳ FloodWait",
        "banned": "❌ заблокирован",
        "session_expired": "🔑 сессия отозвана",
        "deactivated": "❌ аккаунт удалён",
        "deleted": "❌ аккаунт удалён в Telegram",
        "no_session": "⚪ нет сессии",
        "session_busy": "⏸ сессия используется, проверка не выполнена",
        "superseded": "⏸ условия проверки изменились, результат пропущен",
        "save_unavailable": "⚠️ не удалось подтвердить сохранение",
        "unknown": "❓ ошибка проверки",
    }
    # Статусы, считающиеся «здоровыми» для бейджа лога (ok vs error).
    _HEALTHY = {"active"}

    # Проверка шла строго по одному: подключение, get_me, диалог с @SpamBot
    # и пауза 2,5 с — не меньше 5 с на аккаунт. 1 000 аккаунтов проверялись
    # около полутора часов, 5 000 — около семи (замер 08.11.2026). Теперь
    # аккаунты идут параллельно, но ровно по одному на каждый выход в сеть:
    # аккаунты за одним прокси (и все без прокси — это IP сервера) по-прежнему
    # проверяются строго друг за другом, так что ни один IP не видит больше
    # одновременных подключений, чем раньше. Параллельно идут только РАЗНЫЕ
    # прокси, по `CHECK_HEALTH_PARALLEL` одновременно (1 — прежний порядок).
    # Не используем кэш отмены для сетевого допуска. Снимок не блокирует
    # правки и не отзывает подключение, уже начатое после чтения.
    attempt_ended = False
    admission_unavailable = False
    probed = 0
    confirmed_ok = 0
    confirmed_probe_journal_entries = 0
    # A known restriction/authorization finding is a completed observation.
    # Keep the vocabulary canonical; do not reinterpret it as eligibility.
    observed_statuses = _acc_status.DEAD_STATUSES | {"active", "cooldown"}

    async def _check_one(idx: int, acc: dict, current_account: bool) -> None:
        nonlocal errors, deactivated, reactivated, unchanged, superseded, save_unavailable
        nonlocal spamblock_temp, spamblock_perm, attempt_ended, probed
        nonlocal confirmed_ok, confirmed_probe_journal_entries
        if not current_account:
            # No connection was made. Advance the settled-step counter and
            # record an explicit skip, but never persist a verdict for it.
            try:
                written = await _verdict_store.persist(
                    pool, op_id=op_id, requesting_owner=owner_id, worker=_WORKER_ID,
                    claimed_at=claimed_at, account_id=acc["id"], account_owner=acc["owner_id"],
                    revision=acc["health_state_revision"], mode="skip", status="unknown",
                    reason=None, profile=None, step=idx+1, target=f"#{acc['id']}",
                    journal_status="skipped", message="",
                )
            except Exception as exc:
                log.warning("check_accounts_health: cannot confirm skip (%s)", type(exc).__name__)
                save_unavailable += 1
                status_counts["save_unavailable"] = status_counts.get("save_unavailable", 0) + 1
                return
            if written.outcome == "attempt_lost":
                attempt_ended = True
                return
            superseded += 1
            unchanged += 1
            status_counts["superseded"] = status_counts.get("superseded", 0) + 1
            return

        session_str = acc.get("session_str") or ""
        result: dict = {"status": "no_session", "reason": ""}
        try:
            result = await check_account_status_full(
                session_str, _acc=acc, check_spambot=check_spambot
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("_exec_check_accounts_health acc=%s: %s", acc.get("id"), exc)
            result = {"status": "unknown", "reason": f"Ошибка: {_operation_exception_preview(exc)[:60]}"}
            errors += 1

        # The compatibility 'active' status on a mutex refusal is not an
        # observation. Never let it reactivate an account or report a probe.
        busy = result.get("session_busy") is True
        probed += not busy
        status = "session_busy" if busy else result.get("status", "unknown")
        _weak_active = (status == "active"
                        and result.get("restriction_checked") is False)
        _count_key = "alive_unchecked" if _weak_active else status
        # Факты профиля (Premium/фото) пишутся ТОЛЬКО когда проверка их
        # добыла: пустая запись сделала бы «не проверяли» неотличимым от
        # «нет Premium». Время фиксирует account_health_verdict.persist
        # (profile_checked_at=NOW() в той же CTE, что и вердикт).
        _prof = None if busy else result.get("profile")
        mode = (
            "observe" if busy else
            "auth" if result.get("auth_error") else "weak" if _weak_active else
            "active" if status == "active" else "status" if should_persist_account_status(
                status, auth_error=bool(result.get("auth_error")), has_session=bool(session_str))
            else "observe"
        )
        stored_reason = "" if busy else result.get("reason", "")
        reason = stored_reason.strip() if isinstance(stored_reason, str) else ""
        _acc_label = acc.get("first_name") or acc.get("phone") or f"acc#{acc['id']}"
        _verdict = _STATUS_LABELS.get(_count_key, _count_key)
        _log_msg = f"{_verdict}{(' — ' + reason) if reason else ''}"
        try:
            # Never replay: a disconnect may occur after all three writes commit.
            written = await _verdict_store.persist(
                pool, op_id=op_id, requesting_owner=owner_id, worker=_WORKER_ID,
                claimed_at=claimed_at, account_id=acc["id"], account_owner=acc["owner_id"],
                revision=acc["health_state_revision"], mode=mode, status=status, reason=stored_reason,
                profile=_prof if isinstance(_prof, dict) else None,
                step=idx+1, target=str(_acc_label),
                journal_status="skipped" if busy else "ok" if status in _HEALTHY else "error",
                message=_log_msg,
                expected_proxy=acc.get("proxy_url"), permanent_admin=permanent_admin,
            )
        except Exception as exc:
            log.warning("check_accounts_health: cannot confirm save (%s)", type(exc).__name__)
            written = _verdict_store.VerdictWrite("unavailable")
        if written.outcome == "attempt_lost":
            attempt_ended = True
            return
        if written.outcome == "superseded":
            _count_key = "superseded"
            superseded += 1
            unchanged += 1
        elif written.outcome == "unavailable":
            _count_key = "save_unavailable"
            save_unavailable += 1
        else:
            # A current write confirms the probe's journal entry, not that a
            # profile changed or that the account was healthy. A busy skip is
            # not a probe, and a missing acknowledgement is not confirmation.
            if written.outcome == "current" and not busy:
                confirmed_probe_journal_entries += 1
                # A successful check is a confirmed observation, not a claim
                # that the account is healthy. Unknown/no-session results still
                # belong in the journal but cannot inflate the success count.
                if status in observed_statuses:
                    confirmed_ok += 1
            reactivated += written.reactivated
            deactivated += mode == "auth"
            unchanged += mode == "observe" or (mode == "weak" and not written.reactivated)
            if status == "spamblock":
                if result.get("spamblock_kind") == "temp":
                    spamblock_temp += 1
                else:
                    spamblock_perm += 1

        status_counts[_count_key] = status_counts.get(_count_key, 0) + 1


    lanes = _health_check_lanes(accounts)
    parallel = max(1, min(_health_check_parallel(), len(lanes)))
    ready = collections.deque(lanes.keys())
    cancelled = False

    async def _lane_worker() -> None:
        nonlocal admission_unavailable, cancelled, attempt_ended
        while ready and not cancelled and not attempt_ended and not admission_unavailable:
            lane = ready.popleft()
            queue = lanes[lane]
            idx, acc = queue.popleft()
            try:
                current = await pool.fetchrow(
                    _HEALTH_PROBE_CURRENT, op_id, owner_id, _WORKER_ID, claimed_at,
                    acc["id"], acc["owner_id"], acc["health_state_revision"],
                    acc.get("proxy_url"), permanent_admin, timeout=3.0,
                )
            except Exception as exc:
                log.warning("check_accounts_health: current probe admission unavailable (%s)", type(exc).__name__)
                admission_unavailable = True
                return
            if op_status.stop_requested(current):
                cancelled = True
                return
            if not current["current_attempt"]:
                attempt_ended = True
                return
            if cancelled or attempt_ended or admission_unavailable:
                return
            await _check_one(idx, acc, current["current_account"])
            # Полоса возвращается в конец очереди: пока этот аккаунт
            # проверялся, её не брал никто другой, и разные прокси
            # чередуются по кругу.
            if queue:
                ready.append(lane)

    await asyncio.gather(*(_lane_worker() for _ in range(parallel)))
    omitted_note = (f"\n⏸ Не допущены к проверке: {not_claimed} из {candidate_accounts} — не получили аренду в этой попытке."
                    if not_claimed else "")
    if cancelled:
        return {
            "status": "cancelled",
            "checked": probed,
            "summary": f"Отменено. Проверено: {probed}/{n}" + omitted_note,
            **lease_receipt,
        }

    if attempt_ended:
        await _verdict_store.settle_deferred_intent(pool, op_id, owner_id, _WORKER_ID, claimed_at)
        return {"status": "partial", "checked": probed, "ok": confirmed_ok, "failed": 0,
                "summary": "Попытка проверки перестала быть текущей",
                "reason": "Попытка проверки перестала быть текущей", **lease_receipt}

    if admission_unavailable:
        reason = "Не удалось подтвердить допуск; новые подключения остановлены"
        summary = (
            f"⚠️ {reason}.\n"
            f"Подтверждено записей с результатом проверки: {confirmed_probe_journal_entries}."
        )
        if save_unavailable:
            summary += f"\nПодтверждение сохранения не получено: {save_unavailable}."
        return {"status": "partial", "checked": probed, "ok": confirmed_ok, "failed": 0,
                "superseded": superseded,
                "save_unavailable": save_unavailable, "status_counts": status_counts,
                "confirmed_probe_journal_entries": confirmed_probe_journal_entries,
                "reason": reason, "summary": summary, **lease_receipt}

    # Вся раскладка — ОДНОЙ строкой и в порядке важности, а не по алфавиту
    # кодов. Плашка исхода показывает первые строки итога; при раскладке
    # «строка на статус» по алфавиту спам-блок и ошибки проверки уходили за
    # обрез: владелец видел «активен 46, сессия истекла 1» из 52 и не мог
    # понять, куда делись ещё пять (жалоба «несоответствие в данных»).
    _ORDER = list(_STATUS_LABELS)
    parts = []
    for s in sorted(status_counts, key=lambda k: (_ORDER.index(k) if k in _ORDER else len(_ORDER), k)):
        p = f"{_STATUS_LABELS.get(s, s)}: {status_counts[s]}"
        # Уточняем спам-блок разбивкой врем./вечный, если она была.
        if s == "spamblock" and (spamblock_temp or spamblock_perm):
            p += f" (врем.: {spamblock_temp}, вечн.: {spamblock_perm})"
        parts.append(p)
    # Итог проверки — это живой ответ Telegram, а плитки «Аккаунты» — то, что
    # записано в базу. Ошибка связи и отсутствие сессии статус в базе НЕ меняют
    # (иначе сбой прокси объявил бы аккаунт мёртвым), поэтому там такой аккаунт
    # остаётся в прежней плитке, обычно в «Активных». Говорим об этом прямо,
    # чтобы 46 здесь и 49 там не читались как ошибка счёта.
    unchanged_note = (f"\nℹ️ Без подтверждения: {unchanged} — эта проверка не "
                      f"изменила их статус" if unchanged else "")
    deact_note = f"\n🔒 Деактивировано: {deactivated}" if deactivated else ""
    react_note = f"\n🔄 Восстановлено: {reactivated}" if reactivated else ""
    summary = (f"🔍 Проверено {probed} аккаунтов\n" + " · ".join(parts)
               + omitted_note + unchanged_note + deact_note + react_note)

    # Preserve the whole current active owner cohort: its history is used
    # for fleet-wide charts, even when this check selected only one account.
    # History is a separate best-effort write, not evidence for the receipt.
    history_detail = {}
    if not (_cross_owner and account_ids):
        try:
            from services import account_health as _ah

            async with asyncio.timeout(_MANUAL_HEALTH_SNAPSHOT_BUDGET_S):
                snapshot_cohort = {}
                await _ah.load_from_db(pool, owner_id, snapshot_cohort=snapshot_cohort)
                if snapshot_cohort:
                    await _ah._persist_health_snapshots(
                        pool, owner_id, snapshot_cohort=snapshot_cohort, require_confirmation=True,
                    )
        except Exception as exc:
            log.warning("check_accounts_health: optional history unconfirmed op_id=%s (%s)",
                        op_id, type(exc).__name__)
            # The statement might have committed but lost its response. Do
            # not retry here or assert that no row was written.
            history_detail["history_snapshot"] = "unconfirmed"
            summary += "\nℹ️ Обновление истории здоровья не подтверждено."

    return {
        "status": "partial" if (not_claimed or superseded or save_unavailable
                                or status_counts.get("session_busy")
                                or confirmed_ok + errors < probed) else "done",
        **lease_receipt,
        "checked": probed,
        "ok": confirmed_ok,
        "failed": errors,
        "superseded": superseded,
        "save_unavailable": save_unavailable,
        "deactivated": deactivated,
        "reactivated": reactivated,
        "status_counts": status_counts,
        "unchanged": unchanged,
        "spamblock_temp": spamblock_temp,
        "spamblock_perm": spamblock_perm,
        "summary": summary,
        **history_detail,
    }


def _restriction_access_candidates(ent, obs_by_id, observers, dead, *,
                                   pool=None, rr_start=0):
    """Аккаунты-кандидаты на резолв сущности: пары (аккаунт, access_hash), в
    порядке перебора.

    РАСПРЕДЕЛЕНИЕ НАГРУЗКИ (жалоба владельца: «проверку всех сущностей тянут 1–2
    аккаунта, и они ловят спамблок / просадку траста»):
      * ПУБЛИЧНУЮ сущность (@username) резолвит ЛЮБОЙ аккаунт, поэтому НЕ грузим
        управляющего (иначе один аккаунт резолвил бы все свои сотни каналов
        подряд — прямой путь в спамблок). Идём round-robin по пулу наблюдателей:
        каждая следующая сущность — со следующего аккаунта, нагрузка размазана.
      * ПРИВАТНУЮ (без @username) открывает только участник, поэтому управляющий
        (preferred_acc) с его access_hash — первым, остальные живые — фолбэком
        (резолв по участию, hash=0). Не-участник даёт «нечем проверить»
        (probe_error), а не ложный негатив, так что перебор безопасен.

    pool — ограниченный ротационный пул (бережёт и аккаунты от перегруза, и флот
    от монополизации); на промахе добираем остальных наблюдателей. rr_start —
    смещение round-robin (индекс сущности).
    """
    pref = ent.get("preferred_acc")
    is_private = bool(ent.get("is_private"))
    live = [a for a in observers if int(a["id"]) not in dead]
    base = [a for a in (pool if pool is not None else observers)
            if int(a["id"]) not in dead]
    base_ids = {int(a["id"]) for a in base}
    rest = [a for a in live if int(a["id"]) not in base_ids]

    def _rot(seq):
        if not seq:
            return []
        s = rr_start % len(seq)
        return seq[s:] + seq[:s]

    ordered = _rot(base) + rest
    out: list[tuple[dict, int]] = []
    if is_private:
        if pref and pref in obs_by_id and pref not in dead:
            out.append((obs_by_id[pref], int(ent.get("access_hash") or 0)))
        for a in ordered:
            if pref and int(a["id"]) == pref:
                continue
            out.append((a, 0))
        return out
    # Публичная: round-robin по пулу, без приоритета управляющего.
    for a in ordered:
        out.append((a, 0))
    return out


async def _exec_check_owned_restrictions(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Массовая проверка НАШИХ каналов/чатов/ботов на ограничения и теневой бан.

    Read-only операция: аккаунт-наблюдатель резолвит каждую публичную сущность
    владельца, читает флаг ограничения (`restricted`/`restriction_reason`),
    проверяет видимость в глобальном поиске (`contacts.Search`) и — для ботов —
    отвечает ли бот на /start. Вся классификация — в services/entity_restriction_check.

    Аккаунт под сущность выбирается так: для канала предпочтителен управляющий им
    аккаунт (`managed_channels.acc_id` — у него точно есть доступ), для бота и как
    фолбэк — любой свободный аккаунт флота. Коннект наблюдателя открывается один
    раз и переиспользуется на все его сущности (минимум следа). Находки пишутся в
    restriction_events через shadowban_monitor._record_event — чтобы общий пульс
    здоровья видел их, а не появился второй источник правды.
    """
    # infra_memory здесь НЕ импортируем: модуль уже импортирован сверху как
    # _infra_mem, а локальный import делает имя локальным на всю функцию — на
    # любой ветке выше этой строки был бы UnboundLocalError.
    from services import account_manager
    from services import entity_restriction_check as _erc
    from services import shadowban_monitor as _sbm

    only_channels = [int(x) for x in (params.get("channel_ids") or [])]
    only_bots = [int(x) for x in (params.get("bot_ids") or [])]
    exact = params.get("selection_mode") == "exact"

    # ── 1. Сущности владельца ────────────────────────────────────────────────
    # Каналы/чаты: scope по owner_id. DISTINCT ON — один канал может вестись
    # несколькими аккаунтами (строка на acc_id), берём одну с её управляющим acc.
    _ch_where = "WHERE owner_id=$1"
    _ch_args: list = [owner_id]
    if only_channels or exact:
        _ch_where += " AND channel_id = ANY($2::bigint[])"
        _ch_args.append(only_channels)
    ch_rows = [] if exact and not only_channels else await _safe_fetch(
        pool,
        f"SELECT DISTINCT ON (channel_id) channel_id, username, title, type, acc_id, "
        f"access_hash FROM managed_channels {_ch_where} ORDER BY channel_id",
        *_ch_args,
    )
    # Боты: scope по added_by (НЕ owner_id — такой колонки на managed_bots нет).
    _bot_where = "WHERE added_by=$1 AND is_active AND deleted_at IS NULL"
    _bot_args: list = [owner_id]
    if only_bots or exact:
        _bot_where += " AND bot_id = ANY($2::bigint[])"
        _bot_args.append(only_bots)
    bot_rows = [] if exact and not only_bots else await _safe_fetch(
        pool,
        f"SELECT bot_id, username, first_name, token FROM managed_bots {_bot_where}",
        *_bot_args,
    )

    entities: list[dict] = []
    for r in ch_rows or []:
        _type = (r.get("type") or "").lower()
        kind = "group" if _type in _erc.CHANNEL_GROUP_TYPES else "channel"
        _uname = (r.get("username") or "").strip() or None
        entities.append({
            "kind": kind,
            "id": int(r["channel_id"]),
            "username": _uname,
            "title": r.get("title"),
            "access_hash": int(r["access_hash"]) if r.get("access_hash") else None,
            "preferred_acc": int(r["acc_id"]) if r.get("acc_id") else None,
            "is_private": not _uname,
            "bot_id": None,
        })
    for r in bot_rows or []:
        _uname = (r.get("username") or "").strip() or None
        entities.append({
            "kind": "bot",
            "id": int(r["bot_id"]),
            "username": _uname,
            "title": r.get("first_name"),
            "access_hash": None,
            "preferred_acc": None,
            # Бот публичен по @username; без него проверить нечем.
            "is_private": not _uname,
            "bot_id": int(r["bot_id"]),
            "token": r.get("token"),
        })

    if not entities:
        return {"status": "failed",
                "summary": "⚠️ Нет каналов/чатов/ботов для проверки. Сначала подключите их."}

    # ── 2. Аккаунты-наблюдатели ──────────────────────────────────────────────
    # Предохранитель (services/observer_guard): наблюдатель прошлого прогона
    # получил ограничение после него — расписание снимаем, флот не жжём дальше.
    from services import observer_guard as _og
    _hit = await _og.tripped(pool, params)
    if _hit:
        await _og.stop_schedule(pool, op_id, params)
        return {"status": "failed", "stop_reason": "observers_restricted",
                "summary": _og.trip_summary(_hit, "Ограничения и теневой бан")}

    # Наблюдатель — только живой аккаунт без ограничений: ограниченный и сам
    # не всё видит, и проверка добавляла бы ему следа.
    acc_rows = await _safe_fetch(
        pool,
        f"""SELECT a.id, a.session_str, a.first_name, a.phone, a.username,
                  a.device_model, a.system_version, a.app_version,
                  a.lang_code, a.system_lang_code,
                  a.proxy_id, p.proxy_url, p.geo_country
           FROM tg_accounts a
           LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
           WHERE a.owner_id=$1 AND a.is_active=TRUE AND {_og.observer_where("a")}""",
        owner_id,
    )
    observers = [dict(r) for r in (acc_rows or []) if (r.get("session_str") or "").strip()]
    if not observers:
        return {"status": "failed",
                "summary": "⚠️ Нет активного аккаунта без ограничений для проверки."}

    # Карантинные аккаунты не используем как наблюдателей (fail-open: пульс мог не
    # ответить — тогда аккаунт остаётся кандидатом, это осознанный fail-open).
    try:
        _obs_quar = await _infra_mem.quarantined_accounts(
            pool, [acc["id"] for acc in observers])
    except Exception:
        _obs_quar = set()
    healthy: list[dict] = [acc for acc in observers
                           if int(acc["id"]) not in _obs_quar]
    if not healthy:
        return {"status": "requeue",
                "summary": "⏳ Свободные аккаунты сейчас в карантине — попробуйте позже"}
    observers = healthy
    _obs_by_id = {int(a["id"]): a for a in observers}

    # ЛЕНИВЫЙ ЗАХВАТ ФЛОТА. Раньше здесь был upfront-захват ВСЕГО флота
    # (_claim_available_accounts) на всю длительность проверки. Проверка
    # read-only и реально подключает лишь несколько наблюдателей (управляющий
    # сущностью + один внешний на видимость), но держала весь флот 20–30 минут —
    # и параллельные ДЕЙСТВИЯ владельца голодали: strike брал один аккаунт из
    # всего флота, «Проверка статуса аккаунтов» не стартовала 21 минуту и падала
    # «флот занят». Теперь аккаунт захватывается лениво, в _client_for, только
    # когда его реально подключают, и остальной флот свободен для действий.
    # _claim_state["any"] — был ли захвачен хоть один: если весь флот занят
    # (ни одного не дали), ведём себя как прежний upfront-путь — requeue.
    _claim_state = {"any": False}

    n = len(entities)
    await _safe_execute(
        pool, "UPDATE operation_queue SET total_items=$1, done_items=0 WHERE id=$2", n, op_id)

    # ── Пул наблюдателей для РАСПРЕДЕЛЕНИЯ нагрузки ───────────────────────────
    # Проверку всех сущностей раньше тянули 1–2 аккаунта (управляющий резолвил все
    # свои каналы, один аккаунт искал все) — и ловили спамблок/просадку траста.
    # Размазываем: round-robin по ограниченному пулу. Размер пула держит нагрузку
    # на аккаунт ниже безопасного порога (≈ _SAFE_TOUCHES_PER_ACCOUNT резолвов+
    # поисков за прогон) и при этом НЕ забирает весь флот (оставляет резерв под
    # действия владельца). Старт пула сдвигаем по op_id — разные прогоны берут
    # разные аккаунты, риск не копится на одной и той же горстке.
    _SAFE_TOUCHES_PER_ACCOUNT = 40
    # Пул ПОСТОЯННЫЙ (observer_guard.stable_pick): раньше старт сдвигался по
    # op_id, и за несколько прогонов по расписанию сущности сети «трогал» весь
    # флот — после чего наблюдатели получали ограничение «жалоба на материалы».
    # Аккаунты, которые сами ведут каналы владельца, — в последнюю очередь.
    if observers:
        _target_pool = max(2, -(-2 * max(1, n) // _SAFE_TOUCHES_PER_ACCOUNT))  # ceil(2n/safe)
        _pool_size = min(len(observers), _target_pool)
        _pool = _og.stable_pick(observers, _pool_size,
                                avoid_ids=await _og.admin_account_ids(pool, owner_id))
    else:
        _pool = []

    # ── 3. Проход с переиспользованием коннекта наблюдателя ───────────────────
    _clients: dict[int, object] = {}       # acc_id -> подключённый client
    _dead: set[int] = set()                # acc_id, которые не удалось подключить
    _dialogs_done: set[int] = set()        # acc_id, чьи диалоги уже подгружены

    async def _client_for(acc: dict):
        aid = int(acc["id"])
        if aid in _clients:
            return _clients[aid]
        if aid in _dead:
            return None
        # Ленивый захват: держим только реально подключаемую сессию, остальной
        # флот остаётся свободным для действий. Занятый другой операцией аккаунт
        # пропускаем (тот же арбитр, что у действий, — двойной сессии не будет).
        if not await claim_account_for_op(op_id, aid):
            _dead.add(aid)
            return None
        _claim_state["any"] = True
        try:
            c = await account_manager.connect_client(
                acc.get("session_str") or "", device=acc, action_type="op",
                retry_auth_dup=True)
            _clients[aid] = c
            return c
        except Exception as e:
            log.warning("check_owned_restrictions op=%d: наблюдатель acc=%s не подключился: %s",
                        op_id, aid, type(e).__name__)
            _dead.add(aid)
            return None

    async def _ensure_dialogs(aid: int, client) -> None:
        # Приватную сущность без access_hash резолвит только скан диалогов
        # управляющего аккаунта. Делаем ОДИН get_dialogs на аккаунт — он наполняет
        # кэш сущностей сессии, и дальше каждый резолв идёт из кэша, а не сканирует
        # 500 диалогов заново на КАЖДУЮ сущность (иначе 190 каналов = 190 сканов).
        if aid in _dialogs_done:
            return
        _dialogs_done.add(aid)
        try:
            await asyncio.wait_for(client.get_dialogs(limit=None), timeout=90)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug("check_owned_restrictions op=%d: get_dialogs acc=%s не удался: %s",
                      op_id, aid, type(e).__name__)

    def _access_candidates(ent: dict, idx: int):
        # Кандидаты на РЕЗОЛВ+флаги: пары (аккаунт, access_hash для НЕГО), в
        # порядке перебора. Round-robin по пулу (idx — индекс сущности)
        # размазывает нагрузку: публичную резолвит следующий аккаунт пула, а не
        # всегда управляющий. Приватную по-прежнему открывает участник
        # (управляющий первым, остальные фолбэком) — перебор безопасен, не-участник
        # даёт probe_error, а не ложный негатив. Чистая логика и правила — в
        # _restriction_access_candidates (под регрессом).
        return _restriction_access_candidates(
            ent, _obs_by_id, observers, _dead, pool=_pool, rr_start=idx)

    def _pick_search(ent: dict, idx: int):
        # ВНЕШНИЙ аккаунт для проверки видимости: НЕ управляющий этой сущностью
        # (у управляющего она в диалогах и найдётся всегда — ложно-зелёный
        # теневой бан). Round-robin по пулу → поиск тоже размазан по флоту, а не
        # висит на первом аккаунте. На промахе пула добираем любого живого.
        pref = ent.get("preferred_acc")

        def _ok(a):
            aid = int(a["id"])
            return aid not in _dead and not (pref and aid == pref)

        live = [a for a in _pool if _ok(a)] or [a for a in observers if _ok(a)]
        if not live:
            return None
        return live[idx % len(live)]

    counts: dict[str, int] = {}
    findings: list[dict] = []
    _new_blocked: list[str] = []   # впервые замеченные блокировки — для алерта волны
    _new_hidden: list[str] = []    # впервые замеченное скрытие из поиска
    vis_unmeasured = 0   # публичные сущности, где видимость проверить было нечем
    _KIND_RU = {"channel": "Канал", "group": "Чат", "bot": "Бот"}

    try:
        for idx, ent in enumerate(entities):
            if await _is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "summary": f"Отменено. Проверено: {idx}/{n}\n"
                               + _erc.build_summary(counts, n, checked=idx),
                }

            # Весь флот занят другими операциями: за первую сущность перебрали ВСЕХ
            # наблюдателей и ни одного не захватили (все помечены _dead через
            # занятость) — ведём себя как прежний upfront-путь: возвращаем в
            # очередь, а не заваливаем журнал 300 строками «нет аккаунта».
            if not _claim_state["any"] and _dead and len(_dead) >= len(observers):
                return {"status": "requeue",
                        "summary": "⏳ Все аккаунты заняты другими операциями — попробуйте позже"}

            # Внешний аккаунт для видимости — только публичным сущностям и один на
            # сущность (от того, каким аккаунтом резолвим доступ, не зависит).
            search_client = None
            if ent.get("username"):
                _s = _pick_search(ent, idx)
                if _s is not None:
                    search_client = await _client_for(_s)
                if search_client is None:
                    vis_unmeasured += 1

            # Перебор аккаунтов доступа. Для приватной «нечем проверить» у одного
            # аккаунта не финал: это может быть просто не-участник — пробуем
            # следующего, прежде чем сдаться. Публичную резолвит первый же живой.
            _is_private = bool(ent.get("is_private"))
            verdict = None
            for cand, chash in _access_candidates(ent, idx):
                client = await _client_for(cand)
                if client is None:
                    continue
                # Приватную без валидного хэша резолвит только скан диалогов
                # аккаунта (его участие); хэш есть лишь у управляющего — остальным
                # (chash=0) диалоги обязательны. Скан кэшируется один раз на аккаунт.
                if _is_private and not chash:
                    await _ensure_dialogs(int(cand["id"]), client)
                try:
                    # /start боту с аккаунта флота больше не шлём: живость
                    # бота — getMe по его же токену, без аккаунта (ниже).
                    v = await _erc.probe_entity(
                        client, kind=ent["kind"], entity_id=ent["id"],
                        username=ent.get("username"), access_hash=chash,
                        search_client=search_client,
                        do_search=bool(search_client), do_bot_ping=False)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    log.warning("check_owned_restrictions op=%d ent=%s: проба упала: %s",
                                op_id, ent["id"], type(e).__name__)
                    v = _erc.classify(ent["kind"], {"probe_error": type(e).__name__})
                verdict = v
                if _is_private and v["status"] == _erc.STATUS_CHECK_FAILED:
                    continue   # не-участник — пробуем следующего
                break

            if verdict is None:
                # Ни один аккаунт не подключился (все заняты/в карантине/мертвы).
                verdict = _erc.classify(ent["kind"], {
                    "probe_error": "нет доступного аккаунта для проверки "
                                   "(все заняты другими операциями или не подключились)"})
            elif ent["kind"] == "bot" and ent.get("token"):
                _alive = await _og.bot_alive_by_token(ent["token"])
                if _alive is not None:
                    _meta = verdict.get("meta")
                    verdict = _erc.classify("bot", {**(verdict.get("signals") or {}),
                                                    "token_alive": _alive})
                    verdict["meta"] = _meta

            status = verdict["status"]
            counts[status] = counts.get(status, 0) + 1

            _title = (ent.get("title") or (verdict.get("meta") or {}).get("title")
                      or (f"@{ent['username']}" if ent.get("username") else str(ent["id"])))
            _title = redact_secrets(_title, limit=len(_title))[:500]
            _reason = verdict["reason_ru"]
            _reason = redact_secrets(_reason, limit=len(_reason))[:500]
            _label = f"{_KIND_RU.get(ent['kind'], ent['kind'])} «{_title}»"
            _log_msg = f"{verdict['label']} — {_reason}"
            await _journal_write(
                pool,
                "INSERT INTO operation_log(op_id, step_num, target, status, message) "
                "VALUES($1,$2,$3,$4,$5)",
                op_id, idx + 1, str(_label)[:64],
                "error" if _erc.is_problem(status) else "ok", _log_msg[:200],
            )

            # Для карточки сохраняем и неудавшиеся проверки со стабильным ID.
            if status != _erc.STATUS_CLEAN:
                findings.append({"kind": ent["kind"], "title": _title,
                                 "id": ent["id"], "bot_id": ent.get("bot_id"),
                                 "status": status, "reason": _reason})
            # В пульс ограничений попадают только выявленные проблемы.
            if _erc.is_problem(status):
                try:
                    await _sbm._record_event(
                        pool, owner_id,
                        _erc.event_type_for(ent["kind"], status),
                        _erc.severity_for(status),
                        {"entity_id": ent["id"], "kind": ent["kind"],
                         "username": ent.get("username"), "title": _title,
                         "reason": _reason},
                        bot_id=ent.get("bot_id"),
                    )
                except Exception as e:
                    log.debug("check_owned_restrictions: record_event failed: %s", e)

            # Блокировка канала Telegram — то же состояние, что видит сверка
            # (managed_channels.tg_blocked_at): ручная проверка ставит и снимает
            # его так же, иначе экран канала и итог проверки говорили бы разное.
            # Плановая проверка (tg_block_watch.run_scheduled_checks) идёт этим
            # же путём, поэтому здесь же пишутся все отметки, которые показывает
            # экран: блокировка канала и бота, ограничение на отдельных
            # платформах, скрытие из поиска.
            if status != _erc.STATUS_CHECK_FAILED:
                try:
                    from services import tg_block as _tgb, tg_block_watch as _tgbw
                    _sig = verdict.get("signals") or {}
                    _bv = _tgb.block_verdict(_sig.get("restricted"),
                                             _sig.get("restriction_reasons"))
                    _eid = int(ent["id"])
                    if ent["kind"] == "bot":
                        if _bv["blocked"]:
                            if await _tgbw.mark_bot_blocked(pool, owner_id, _eid, _bv["reason"]):
                                _new_blocked.append(_title)
                        elif status == _erc.STATUS_CLEAN:
                            await _tgbw.clear_bot_blocked(pool, owner_id, _eid)
                    else:
                        if _bv["blocked"]:
                            if await _tgbw.mark_channel_blocked(pool, owner_id, _eid,
                                                                _bv["reason"]):
                                _new_blocked.append(_title)
                        else:
                            if status == _erc.STATUS_CLEAN:
                                await _tgbw.clear_channel_blocked(pool, owner_id, _eid)
                            await _tgbw.sync_partial(
                                pool, owner_id,
                                {_eid: _bv["reason"]} if _bv["partial"] else {},
                                [] if _bv["partial"] else [_eid])
                        if status == _erc.STATUS_HIDDEN:
                            if await _tgbw.set_search_hidden(pool, owner_id, _eid, True):
                                _new_hidden.append(_title)
                        elif status == _erc.STATUS_CLEAN and ent.get("username"):
                            await _tgbw.set_search_hidden(pool, owner_id, _eid, False)
                except Exception as e:
                    log.debug("check_owned_restrictions: отметка ограничения не записана: %s", e)

            await _safe_execute(
                pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)

            # Бережный темп: read-only, но резолв+поиск с одного аккаунта подряд —
            # это запросы к Telegram, разносим их, чтобы не ловить FloodWait.
            if idx + 1 < n:
                await asyncio.sleep(random.uniform(2.0, 4.0))
    finally:
        for c in _clients.values():
            try:
                await c.disconnect()
            except Exception:
                pass
        # Кто смотрел — первыми к @SpamBot и в params следующего круга: так
        # предохранитель видит ограничение наблюдателя уже на следующем прогоне.
        _used = list(_clients.keys())
        await _og.mark_for_recheck(pool, _used)
        _og.remember_run(params, _used)

    if _new_blocked:
        try:
            from services import tg_block_watch as _tgbw
            await _tgbw.check_wave(pool, bot, owner_id)
        except Exception as e:
            log.debug("check_owned_restrictions: проверка волны не удалась: %s", e)

    summary = _erc.build_summary(counts, n)
    # Честность про непроверенную видимость: если у владельца всего один аккаунт
    # (или все связаны с сущностью), внешнего наблюдателя нет — теневой бан по
    # видимости в поиске проверить нечем. Прямо говорим об этом, а не молчим.
    if vis_unmeasured:
        summary += (f"\n\nℹ️ Видимость в поиске не проверена у {vis_unmeasured} "
                    f"публичных сущностей: для этого нужен второй аккаунт, не "
                    f"связанный с сущностью. Ограничения и доступность проверены.")
    return {
        "status": "done",
        "checked": n,
        "counts": counts,
        "findings": findings,
        "findings_version": 2,
        "visibility_unmeasured": vis_unmeasured,
        "summary": summary,
        # Плановой проверке есть о чём сказать, только если нашлось новое.
        "notify_owner": bool(_new_blocked or _new_hidden),
    }


async def _db_get_account_for_telethon(pool, acc_id: int, owner_id: int):
    from database import db as _db
    return await _db.get_account_for_telethon(pool, acc_id, owner_id)


async def _exec_scan_owned_resources(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Сканировать каналы/группы, где аккаунт является создателем/администратором,
    и импортировать найденные ресурсы в managed_channels с учётом лимита подписки."""
    from services import account_manager
    from bot.utils.subscription import get_channel_limit
    from database import db as _db

    account_ids = [int(x) for x in (params.get("account_ids") or [])]

    _ACCOUNT_COLS = """
        SELECT a.id, a.session_str, a.first_name, a.phone, a.username,
               a.device_model, a.system_version, a.app_version,
               a.lang_code, a.system_lang_code, a.cf_relay_url,
               a.proxy_id, p.proxy_url, p.geo_country
        FROM tg_accounts a
        LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
    """
    if account_ids:
        rows = await _safe_fetch(
                pool,
            _ACCOUNT_COLS + "WHERE a.owner_id=$1 AND a.id = ANY($2::bigint[])",
            owner_id, account_ids,
        )
    else:
        rows = await _safe_fetch(
                pool,
            _ACCOUNT_COLS + "WHERE a.owner_id=$1 AND a.is_active=TRUE",
            owner_id,
        )
    accounts = [dict(r) for r in rows]
    if not accounts:
        return {"status": "failed", "reason": "Нет аккаунтов для сканирования"}

    # Отказной захват: каждый аккаунт работает своей живой сессией.
    claimed_ids = await try_claim_accounts([int(a["id"]) for a in accounts])
    if not claimed_ids:
        return {"status": "requeue",
                "reason": "Все аккаунты заняты другой операцией — попробуйте позже"}
    _busy = len(accounts) - len(claimed_ids)
    accounts = [a for a in accounts if int(a["id"]) in set(claimed_ids)]

    try:

        n = len(accounts)
        await _safe_execute(
                pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", n, op_id)

        chan_limit = await get_channel_limit(pool, owner_id)
        current_count = await _safe_fetchval(
                pool,
            "SELECT COUNT(*) FROM managed_channels WHERE owner_id=$1", owner_id
        ) or 0
        slots_remaining = chan_limit - int(current_count)

        total_imported = 0
        dead_acc_ids: list[int] = []
        acc_lines: list[str] = []

        for idx, acc in enumerate(accounts):
            if await _is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "scanned": idx,
                    "imported": total_imported,
                    "summary": f"Отменено. Просканировано: {idx}/{n}, импортировано: {total_imported}",
                }

            acc_id = acc["id"]
            label = (
                acc.get("first_name") or acc.get("username") or acc.get("phone") or f"ID {acc_id}"
            )
            _lines_before = len(acc_lines)

            try:
                session_str = acc.get("session_str") or ""
                result = await account_manager.scan_owned_assets(
                    session_str, _acc=acc
                )
                err = result.get("error")
                owned = result.get("channels", []) + result.get("groups", [])

                if owned:
                    if slots_remaining <= 0:
                        acc_lines.append(f"⛔️ {label}: лимит каналов исчерпан")
                    else:
                        to_import = owned[:slots_remaining]
                        # add_managed_channels — НЕ upsert_managed_channels(): to_import — срез
                        # owned, обрезанный по остатку квоты подписки (slots_remaining), а не
                        # полный список ресурсов аккаунта. upsert_managed_channels() удалила бы
                        # ВСЕ ранее сохранённые каналы аккаунта, если квота урезала to_import
                        # относительно того, что уже было импортировано раньше (например, при
                        # повторном скане после понижения тарифа или когда квоту уже выбрали
                        # другие аккаунты раньше в этом же цикле).
                        imported = await _db.add_managed_channels(pool, owner_id, acc_id, to_import)
                        total_imported += imported
                        slots_remaining -= imported
                        skipped = len(owned) - len(to_import)
                        extra = f", пропущено {skipped} (лимит)" if skipped else ""
                        acc_lines.append(f"✅ {label}: {len(to_import)} ресурсов ({imported} новых{extra})")
                elif err:
                    err_low = err.lower()
                    is_dead = any(
                        x in err_low
                        for x in ("auth", "session", "unauthorized", "key is not registered",
                                  "registered in the system", "authkey", "auth_key")
                    )
                    if is_dead:
                        dead_acc_ids.append(acc_id)
                        try:
                            await pool.execute(
                                "UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", acc_id
                            )
                        except Exception as e:
                            log.warning("scan_owned_resources: deactivate dead acc %s failed: %s", acc_id, e)
                        acc_lines.append(f"🔑 {label}: ключ отозван — нужна переавторизация")
                    elif "flood" in err_low:
                        acc_lines.append(f"⏳ {label}: FloodWait")
                    else:
                        acc_lines.append(f"❌ {label}: {err[:80]}")
                else:
                    acc_lines.append(f"ℹ️ {label}: нет каналов/групп с правами admin/creator")

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                exc_s = str(exc).lower()
                if any(x in exc_s for x in ("auth", "key is not registered", "registered in the system")):
                    dead_acc_ids.append(acc_id)
                    try:
                        await pool.execute(
                            "UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", acc_id
                        )
                    except Exception as e:
                        log.warning("scan_owned_resources: deactivate dead acc %s failed: %s", acc_id, e)
                    acc_lines.append(f"🔑 {label}: ключ отозван — нужна переавторизация")
                else:
                    acc_lines.append(f"❌ {label}: {str(exc)[:60]}")

            # Per-account запись в лог операции — раньше acc_lines с детальным
            # результатом по каждому аккаунту НИКУДА не шли (сводка их не включает),
            # т.е. вся детализация вычислялась и терялась. Теперь она видна в секции
            # «📋 Лог» деталей операции. Статус бейджа выводим по эмодзи-префиксу.
            if len(acc_lines) > _lines_before:
                _line = acc_lines[-1]
                if _line.startswith("✅"):
                    _lstatus = "ok"
                elif _line.startswith(("⛔️", "ℹ️")):
                    _lstatus = "skip"
                else:
                    _lstatus = "error"
                await _journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message) "
                    "VALUES($1,$2,$3,$4,$5)",
                    op_id, idx + 1, str(label)[:64], _lstatus, _line[:200],
                )

            await _safe_execute(
                    pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)

        dead_count = len(dead_acc_ids)
        dead_note = f"\n🔑 Мёртвых сессий: {dead_count}" if dead_count else ""
        # Показываем детализацию по аккаунтам прямо в сводке (до 10 строк, остальное —
        # в секции «📋 Лог»). Раньше acc_lines собирались, но нигде не отображались.
        detail = ""
        if acc_lines:
            shown = acc_lines[:10]
            detail = "\n\n" + "\n".join(shown)
            if len(acc_lines) > len(shown):
                detail += f"\n… ещё {len(acc_lines) - len(shown)} (см. лог операции)"
        summary = (
            f"🔎 Просканировано {n} аккаунтов\n"
            f"📡 Импортировано новых ресурсов: {total_imported}{dead_note}{detail}"
        )

        return {
            "status": "done",
            "scanned": n,
            "imported": total_imported,
            "dead": dead_count,
            "summary": summary,
        }
    finally:
        await release_accounts(claimed_ids)


# Потолок прямых GetFullChannel за один прогон обновления. Запрос читающий и
# сам по себе безобиден, но пятьсот подряд с одной сессии — уже поведение, на
# которое Telegram отвечает FloodWait. Остальное доберёт фоновый drift_detector.
_MEMBERS_REFRESH_CAP = max(1, int(os.getenv("CHANNELS_MEMBERS_REFRESH_CAP", "200") or 200))


async def _persist_network_node(
    conn, *, node_id, ref_id, title, owner_id, acc_id, username, access_hash, asset_type,
    keep_catalog=False,
):
    if owner_id is not None and acc_id is not None:
        conflict = ("DO NOTHING" if keep_catalog
                    else "DO UPDATE SET title=$4, access_hash=$6, type=$7")
        await conn.execute(
            "INSERT INTO managed_channels(owner_id, acc_id, "
            "channel_id, title, username, access_hash, type) "
            "VALUES($1,$2,$3,$4,$5,$6,$7) "
            "ON CONFLICT(owner_id, channel_id) " + conflict,
            int(owner_id), int(acc_id), int(ref_id), title,
            username, int(access_hash or 0), asset_type,
        )
    marked = await conn.execute(
        "UPDATE network_nodes SET status='created', ref_id=$1, "
        "config=config - 'creation_operation' - 'creation_account' "
        "WHERE id=$2 AND (ref_id IS NULL OR ref_id=$1)",
        int(ref_id), int(node_id),
    )
    if marked != "UPDATE 1":
        raise RuntimeError("узел уже изменился")


async def _store_project_create_receipt(pool, project, op, fields):
    # Factual evidence only. The operation may have been cancelled while
    # Telegram answered; this insert never authorizes another Telegram call.
    try:
        saved = await asyncio.wait_for(pool.fetchval(
            """INSERT INTO project_create_receipts
                       (node_id,project_id,owner_id,op_id,account_id,target_id,title,username,access_hash,asset_type)
                 SELECT n.id,p.id,p.owner_id,$4,$5,$6,$7,$8,$9,$10
                   FROM network_nodes n JOIN network_instances p ON p.id=n.instance_id
                   JOIN operation_queue q ON q.id=$4 AND q.owner_id=p.owner_id AND q.op_type='deploy_network'
                  WHERE n.id=$1 AND p.id=$2 AND p.owner_id=$3
                    AND n.ref_id IS NULL AND n.status='creation_unconfirmed'
                    AND n.config->>'creation_operation'=$4::bigint::text
                    AND n.config->>'creation_account'=$5::bigint::text
                    AND q.params->>'instance_id'=$2::bigint::text
                    AND q.params->>'account_id'=$5::bigint::text
                 ON CONFLICT (node_id) DO NOTHING RETURNING node_id""",
            fields["node_id"],project,fields["owner_id"],op,fields["acc_id"],fields["ref_id"],
            fields["title"],fields["username"],fields["access_hash"],fields["asset_type"],timeout=1.,
        ), timeout=1.)
        return bool(saved)
    except Exception as exc:
        log.warning("project receipt unavailable op=%s error=%s", op, type(exc).__name__)
        return False


async def _restore_project_create_receipt(conn, owner, project, op, account):
    # Called under the exact-claim gate, on its transaction. Keep receipt
    # selection, node lock and the local repair in one server round trip.
    # The catalogue conflict must preserve a newer, independently synced card.
    row = await conn.fetchrow(
        """WITH valid AS MATERIALIZED (
               SELECT r.node_id,r.target_id,r.title,r.owner_id,r.account_id,
                      r.username,r.access_hash,r.asset_type
                 FROM project_create_receipts r JOIN network_nodes n ON n.id=r.node_id
                 JOIN network_instances p
                   ON p.id=n.instance_id AND p.id=r.project_id AND p.owner_id=r.owner_id
                WHERE r.owner_id=$1 AND r.project_id=$2 AND r.op_id=$3 AND r.account_id=$4
                  AND n.ref_id IS NULL AND n.status='creation_unconfirmed'
                  AND n.config->>'creation_operation'=r.op_id::text
                  AND n.config->>'creation_account'=r.account_id::text
                  AND COALESCE(NULLIF(btrim(n.label),''),'Объект')=r.title
                  AND ((n.node_type='channel' AND r.asset_type='channel')
                       OR (n.node_type IN ('group','chat')
                           AND r.asset_type IN ('group','chat','supergroup','megagroup','gigagroup')))
                ORDER BY r.node_id LIMIT 1 FOR UPDATE OF n,r
           ), catalogue AS (
               INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,username,access_hash,type)
               SELECT owner_id,account_id,target_id,title,username,access_hash,asset_type FROM valid
               ON CONFLICT(owner_id,channel_id) DO NOTHING
           ), marked AS (
               UPDATE network_nodes n SET status='created',ref_id=v.target_id,
                      config=n.config - 'creation_operation' - 'creation_account'
                 FROM valid v WHERE n.id=v.node_id AND (n.ref_id IS NULL OR n.ref_id=v.target_id)
               RETURNING n.id
           ), consumed AS (
               DELETE FROM project_create_receipts r USING marked m
                WHERE r.node_id=m.id AND r.op_id=$3 RETURNING r.node_id
           ), progressed AS (
               UPDATE operation_queue SET done_items=CASE WHEN total_items>0
                  THEN LEAST(total_items,COALESCE(done_items,0)+1) ELSE COALESCE(done_items,0)+1 END
                WHERE id=$3 AND owner_id=$1 AND op_type='deploy_network'
                  AND EXISTS (SELECT 1 FROM consumed)
               RETURNING id
           )
           SELECT valid.node_id, EXISTS (SELECT 1 FROM progressed) AS restored FROM valid""",
        owner,project,op,account,
    )
    if not row:
        return None
    if not row["restored"]:
        # A trigger suppressing node/receipt/progress writes cannot turn
        # a partial repair into success; the enclosing gate rolls it back.
        raise RuntimeError("неполная запись подтверждённого ресурса")
    return row["node_id"]


async def _record_network_node(
    pool, *, node_id: int, ref_id: int, title: str = "",
    owner_id: int | None = None, acc_id: int | None = None,
    username=None, access_hash: int = 0, asset_type: str = "channel", receipt_op=None,
) -> bool:
    """Записать СОЗДАННЫЙ узел связки: каталог и отметку узла одной транзакцией.

    Отметка `ref_id` — дверь: развёртывание пропускает узел, у которого она уже
    стоит. Повтор прогона здесь норма, а не редкость (рабочая ветка едет в прод
    на каждом пуше, рестарт возвращает операцию в очередь и гонит её по узлам с
    начала), поэтому потерянная отметка стоит ВТОРОГО канала с тем же
    названием.

    Писалась отметка через `network_builder.update_node_status`, который
    исключений не бросает: он возвращает `{'ok': False}` и пишет
    предупреждение в лог. Результат никто не смотрел, а сама запись шла вторым
    запросом после записи в каталог — то есть два окна, и оба открытые.

    Отметить ДО создания нельзя: `ref_id` появляется только вместе с каналом.
    Поэтому окно сжимается до одной атомарной записи — ровно так уже устроен
    Global Presence в этом же файле, — и запись повторяется.

    `owner_id`/`acc_id` не заданы — каталог не трогаем: нода-сообщество
    регистрируется своим путём (`nodes_engine`), и в `managed_channels` её
    место не здесь.

    Возвращает True, если запись легла.
    """
    for _attempt in (1, 2, 3):
        try:
            async with pool.acquire() as _conn:
                async with _conn.transaction():
                    await _persist_network_node(
                        _conn,node_id=node_id,ref_id=ref_id,title=title,owner_id=owner_id,
                        acc_id=acc_id,username=username,access_hash=access_hash,asset_type=asset_type,
                    )
                    if receipt_op is not None:
                        await _conn.execute(
                            "DELETE FROM project_create_receipts WHERE node_id=$1 AND op_id=$2",
                            node_id,receipt_op,
                        )
            return True
        except Exception as e:
            if _attempt < 3:
                await asyncio.sleep(0.5 * _attempt)
                continue
            log.error(
                "deploy_network: объект «%s» (id %s) создан, но узел %s его НЕ "
                "запомнил (%s) — нужно восстановить подтверждённую запись, "
                "не создавая ресурс повторно",
                title or "узел", ref_id, node_id, e,
            )
    _reliability_metric("infragram_network_node_mark_write_failures_total")
    return False


class _LocallyRestoredProjectResult(dict):
    """In-process evidence after the receipt transaction, with no payload flag."""


class _ProjectAttemptStopped(Exception):
    """This project attempt is no longer entitled to send the next step."""


async def _project_effect_gate(pool, op_id, owner_id, claimed_at, action=None):
    """Serialize the last local admission (and any write-ahead marker) with stop."""
    if claimed_at is None:
        return await action(pool) if action else True
    try:
        async with pool.acquire(timeout=1.0) as conn, conn.transaction():
            current = await conn.fetchrow(
                """SELECT pause_requested,requires_approval,scheduled_for>now() AS deferred
                   FROM operation_queue
                   WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4
                     AND status='running' AND op_type='deploy_network' FOR UPDATE""",
                op_id, owner_id, _WORKER_ID, claimed_at, timeout=1.0,
            )
            if current:
                if current["pause_requested"]:
                    status = "paused"
                elif current["requires_approval"]:
                    status = "waiting_approval"
                elif current["deferred"]:
                    status = "pending"
                else:
                    return await asyncio.wait_for(action(conn), timeout=1.0) if action else True
                await conn.execute(
                    "UPDATE operation_queue SET status=$2,started_at=NULL,claimed_by=NULL WHERE id=$1",
                    op_id,status,timeout=1.0,
                )
    except TimeoutError as exc:
        raise RuntimeError("Не удалось подтвердить допуск к шагу развёртывания") from exc
    raise _ProjectAttemptStopped


async def _exec_deploy_network(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict, *, claimed_at=None
) -> dict:
    """Развернуть связку (Фаза 2): по плану создать недостающие узлы-каналы/группы
    через фабрику, записать их id обратно в узлы, и по рёбрам «admin» назначить
    бот-/аккаунт-узлы администраторами созданных каналов. Под губернатором.

    Боты автоматически не создаются (нужен @BotFather) — такие узлы помечаются как
    требующие ручного шага. Каждый узел/ребро изолирован (fail-open по элементу).
    Использует обычный безопасный путь аккаунт-сессии — новых параллельных
    подключений не вводит.
    """
    from services import network_builder as _nb, account_manager
    confirmed = "topology_digest" in params
    # Бренд-бот/промо — только free-tier (см. фабрику каналов и create_channel).
    try:
        from services import brand_injection as _bi_gate
        _brand_free = await _bi_gate.is_user_free_tier(pool, owner_id)
    except Exception:
        _brand_free = True
    try:
        instance_id = int(params.get("instance_id"))
    except (TypeError, ValueError):
        return {"status": "failed", "summary": "⚠️ Связка: не указан instance_id"}
    d = await _nb.get_instance_detail(pool, owner_id, instance_id)
    if not d:
        return {"status": "failed", "summary": "⚠️ Связка не найдена"}
    if confirmed:
        account_id = params.get("account_id")
        if not _nb.project_pilot_enabled(owner_id):
            return {"status": "failed", "summary": "Доступ к пилоту отозван"}
        if type(account_id) is not int or not await _nb.deployment_account(pool, owner_id, account_id):
            return {"status": "failed", "summary": "Выбранный аккаунт недоступен"}
    nodes, edges = d["nodes"], d["edges"]
    unresolved = any(n.get("status") == "creation_unconfirmed" and not n.get("ref_id") for n in nodes)
    if unresolved:
        if confirmed and claimed_at is not None:
            try:
                recovered = await _project_effect_gate(
                    pool,op_id,owner_id,claimed_at,
                    lambda conn: _restore_project_create_receipt(conn,owner_id,instance_id,op_id,account_id),
                )
            except _ProjectAttemptStopped:
                raise
            except Exception as exc:
                log.warning("project local repair failed op=%s error=%s",op_id,type(exc).__name__)
                return {"status":"failed","summary":"Требуется сверка: не удалось записать подтверждённый ресурс."}
            if recovered is not None:
                left = sum(not n.get("ref_id") and n["id"] != recovered for n in nodes)
                left += sum((e.get("edge_type") or "").lower() not in ("ownership","partnership") for e in edges)
                note = "Созданный ресурс привязан по сохранённому ответу Telegram."
                return _LocallyRestoredProjectResult(
                    status="partial" if left else "done", created=1, ok=1, failed=left,
                    summary=note + (f" Осталось шагов: {left}. Откройте новый план." if left else ""),
                )
    # Earlier successful nodes can change the digest before a local-only
    # repair. An old digest is still never used to send further Telegram work.
    if confirmed and params["topology_digest"] != _nb.deployment_topology_digest(d):
        return {"status": "failed", "summary": "Топология изменилась. Сверьте результат и откройте новый предпросмотр."}
    if unresolved:
        return {"status": "failed", "summary": "Требуется сверка: откройте план проекта и привяжите уже созданный ресурс"}

    # Аккаунт-создатель: явный или первый живой с сессией.
    acc = None
    want_acc = params.get("account_id")
    if want_acc:
        # Оператор указал конкретный аккаунт — грузим ровно его (аккаунт уже
        # выбран, флуд-выбор не нужен). Каноническая загрузка по id даёт полный
        # транспорт (owner_id + cf_relay_url).
        from database import db as _db
        acc = await _db.get_account_for_telethon(pool, int(want_acc), owner_id)
    else:
        # Одна дверь: аккаунт не указан — берём через флуд-осознанный выбор,
        # а не первый попавшийся по id (мимо кулдауна/мёртвых статусов).
        from services import resource_selector as _rsel
        acc = await _rsel.select_account(pool, owner_id, min_trust_score=0.0)
    if not acc:
        return {"status": "failed", "summary": "⚠️ Связка: нет активного аккаунта с сессией"}

    # Отказной захват: операция работает живой сессией аккаунта. Без захвата он
    # мог параллельно вести другую операцию → две сессии на одном auth-key.
    if not await try_claim_account(int(acc["id"])):
        return {"status": "requeue",
                "summary": "⏳ Аккаунт занят другой операцией — попробуйте позже"}
    _claimed_acc = int(acc["id"])
    progress_claim = ((owner_id, _WORKER_ID, claimed_at),) if claimed_at is not None else ()

    try:

        if confirmed:
            async def record_start(conn):
                return await conn.fetchval(
                    """INSERT INTO operation_log(op_id,step_num,target,status,message)
                       SELECT $1,0,'deploy_start','info','Начато развёртывание подтверждённого плана'
                       WHERE NOT EXISTS (SELECT 1 FROM operation_log WHERE op_id=$1 AND target='deploy_start')
                       RETURNING id""", op_id)
            if claimed_at is None:
                async with pool.acquire() as conn, conn.transaction():
                    await conn.fetchval("SELECT id FROM operation_queue WHERE id=$1 FOR UPDATE", op_id)
                    started = await record_start(conn)
            else:
                started = await _project_effect_gate(pool, op_id, owner_id, claimed_at, record_start)
            if not started:
                return {"status": "failed", "summary": "Требуется сверка результата предыдущей попытки"}

        node_ref: dict[int, int] = {n["id"]: n["ref_id"] for n in nodes if n.get("ref_id")}
        node_type: dict[int, str] = {n["id"]: (n.get("node_type") or "").lower() for n in nodes}
        created = wired = 0
        # Узлы, чей объект создан, но отметка не записалась. Без этого счёта
        # отказ был невидим: прогон закрывался «готово», а следующий создавал
        # второй такой же канал.
        unmarked = 0
        manual: list[str] = []
        # Счётчик шагов общий на оба цикла: план (plan_deployment) считает шагом
        # каждый недостающий узел и каждое ребро, и total_items операции равен
        # именно этой сумме. Без отметок полоса стояла на нуле, хотя создание
        # одного канала занимает 30–60 секунд.
        _done_n = 0
        for n in nodes:
            if await _is_cancelled(pool, op_id):
                await _mark_progress(pool, op_id, _done_n, *progress_claim)
                return {"status": "cancelled", "created": created, "wired": wired,
                        "summary": f"Отменено. Создано {created}, связано {wired}."}
            if n.get("ref_id"):
                continue  # существующий узел шагом плана не был — счётчик не двигаем
            await _mark_progress(pool, op_id, _done_n, *progress_claim)
            _done_n += 1
            ntype = (n.get("node_type") or "").lower()
            label = (n.get("label") or "").strip() or "Объект"
            if ntype in ("channel", "group", "chat"):
                reserved = await _project_effect_gate(
                    pool, op_id, owner_id, claimed_at,
                    lambda conn: _nb.reserve_network_creation(conn, owner_id, instance_id,
                                                               n["id"], op_id, int(acc["id"])),
                )
                if not reserved:
                    return {"status": "partial" if created else "failed", "ok": created, "failed": 1,
                            "summary": f"План изменился или узел #{n['id']} требует сверки. Откройте новый план."}
                try:
                    res = await account_manager.create_channel(
                        acc["session_str"], label,
                        megagroup=ntype in ("group", "chat"), _acc=acc,
                        brand_promo=_brand_free and not confirmed)
                except Exception as exc:
                    log.warning("network_create_uncertain op=%s node=%s kind=%s", op_id, n["id"], type(exc).__name__)
                    res = None
                ch_id = res.get("channel_id") if isinstance(res, dict) else None
                if not ch_id or res.get("error"):
                    if isinstance(res, dict) and res.get("creation_refused") is True:
                        await _nb.clear_refused_network_creation(pool, owner_id, instance_id, n["id"], op_id)
                        manual.append(f"{label}: Telegram отказал в создании")
                        continue
                    return {"status": "partial" if created else "failed", "ok": created, "failed": 1,
                            "summary": f"Требуется сверка создания узла #{n['id']}. Повтор до сверки остановлен."}
                fields = dict(
                    node_id=n["id"],ref_id=int(ch_id),title=label,owner_id=owner_id,acc_id=int(acc["id"]),
                    username=res.get("username") or None,access_hash=int(res.get("access_hash") or 0),
                    asset_type=res.get("type") or ("group" if ntype in ("group","chat") else "channel"),
                )
                receipt = (confirmed and claimed_at is not None
                           and await _store_project_create_receipt(pool,instance_id,op_id,fields))
                if not await _record_network_node(pool, **fields, **({"receipt_op":op_id} if receipt else {})):
                    if receipt:
                        message = "Ответ Telegram сохранён. Повторим только запись в каталог."
                        return {"status":"requeue","project_local_repair":True,"created":created,"ok":created,
                                "reason":message,"summary":message}
                    return {"status": "partial" if created else "failed", "ok": created, "failed": 1,
                            "unmarked": 1, "created": created, "wired": wired,
                            "summary": f"Требуется сверка узла #{n['id']}: Telegram вернул ID {ch_id}, но запись не подтвердилась."}
                node_ref[n["id"]] = ch_id
                created += 1
                await _governed_sleep(pool, owner_id, random.uniform(30, 60))
            elif ntype in ("node", "community"):
                # Нода-сообщество = форум-супергруппа + регистрация community_node.
                await _project_effect_gate(pool, op_id, owner_id, claimed_at)
                try:
                    res = await account_manager.create_forum_supergroup(
                        acc["session_str"], label, _acc=acc, brand_promo=not confirmed)
                except Exception as e:
                    manual.append(f"{label}: ошибка создания ноды ({str(e)[:60]})")
                    continue
                if confirmed and isinstance(res, dict) and res.get("requires_reconciliation"):
                    return {"status": "failed", "summary": f"Требуется сверка создания узла #{n['id']}"}
                ch_id = res.get("channel_id") if isinstance(res, dict) else None
                if not ch_id or res.get("error"):
                    manual.append(f"{label}: {str((res or {}).get('error') or 'нода не создана')[:60]}")
                    continue
                from services import nodes_engine as _ne
                cnode = await _ne.register_community_node(pool, owner_id, int(ch_id), label)
                # Аккаунт-создатель = владелец супергруппы → пишем его админом ноды,
                # чтобы назначение стаффа (community_set_staff) было кому промоутить.
                try:
                    await _ne.add_node_member(pool, int(cnode["id"]), int(acc["id"]), "admin")
                except Exception:
                    pass
                if not await _record_network_node(
                        pool, node_id=n["id"], ref_id=int(ch_id), title=label):
                    manual.append(
                        f"{label}: нода создана (id {ch_id}), но узел плана её "
                        f"не запомнил — свяжите вручную")
                    unmarked += 1
                    continue
                node_ref[n["id"]] = int(ch_id)
                created += 1
                await _governed_sleep(pool, owner_id, random.uniform(30, 60))
            elif ntype == "bot":
                manual.append(f"{label}: бота создайте через @BotFather (Manager Mode)")

        # Рёбра: admin — назначить узел-источник администратором узла-канала;
        # attach/link — прикрепить группу как чат обсуждений к каналу. Всё делает
        # аккаунт-создатель (владелец созданных объектов). crosspost — нативного API
        # нет, помечаем как ручной шаг.
        for e in edges:
            etype = (e.get("edge_type") or "").lower()
            if await _is_cancelled(pool, op_id):
                await _mark_progress(pool, op_id, _done_n, *progress_claim)
                return {"status": "cancelled", "created": created, "wired": wired,
                        "summary": f"Отменено. Создано {created}, связано {wired}."}
            if etype in ("ownership", "partnership"):
                continue  # local metadata, not a Telegram deployment step
            await _mark_progress(pool, op_id, _done_n, *progress_claim)
            _done_n += 1
            s_id, t_id = e.get("source_node_id"), e.get("target_node_id")
            src_ref, dst_ref = node_ref.get(s_id), node_ref.get(t_id)
            if etype == "admin":
                if not dst_ref or not src_ref:
                    continue
                await _project_effect_gate(pool, op_id, owner_id, claimed_at)
                try:
                    if await account_manager.promote_to_admin(
                            acc["session_str"], dst_ref, int(src_ref), _acc=acc):
                        wired += 1
                        await _governed_sleep(pool, owner_id, random.uniform(10, 25))
                except Exception as ex:
                    log.debug("_exec_deploy_network admin op=%d: %s", op_id, ex)
            elif etype in ("attach", "link"):
                if not src_ref or not dst_ref:
                    continue
                # Канал = broadcast-узел, группа = megagroup-узел. Определяем по типу.
                if node_type.get(s_id) in ("group", "chat") and node_type.get(t_id) == "channel":
                    channel_ref, group_ref = dst_ref, src_ref
                else:
                    channel_ref, group_ref = src_ref, dst_ref
                await _project_effect_gate(pool, op_id, owner_id, claimed_at)
                try:
                    if await account_manager.set_discussion_group(
                            acc["session_str"], channel_ref, group_ref, _acc=acc):
                        wired += 1
                        await _governed_sleep(pool, owner_id, random.uniform(10, 25))
                except Exception as ex:
                    log.debug("_exec_deploy_network attach op=%d: %s", op_id, ex)
            elif etype == "crosspost":
                # Нативного кросспоста нет — создаём правило пересылки src → dst.
                # Запускается по требованию/расписанию (op crosspost_run).
                if not src_ref or not dst_ref:
                    continue
                await _project_effect_gate(pool, op_id, owner_id, claimed_at)
                saved = await _safe_execute(
                    pool,
                    "INSERT INTO crosspost_links(owner_id, source_channel_id, target_channel_id, account_id) "
                    "VALUES($1,$2,$3,$4) ON CONFLICT (owner_id, source_channel_id, target_channel_id) "
                    "DO UPDATE SET enabled=TRUE, account_id=EXCLUDED.account_id",
                    owner_id, int(src_ref), int(dst_ref), acc["id"])
                if saved == "INSERT 0 1":
                    wired += 1

        try:
            from services.organism import spine
            await spine.emit(pool, owner_id, "network_deployed",
                             {"instance_id": instance_id, "created": created, "wired": wired})
        except Exception:
            pass
        await _mark_progress(pool, op_id, _done_n, *progress_claim)
        parts = [f"🔗 Создано {created}, настроено связей {wired}"]
        if unmarked:
            # Работа была, но не доведена: объекты созданы, а план их не знает.
            # Закрывать это как «готово» нельзя — повтор создаст их заново.
            parts.append(
                f"⚠️ Не запомнено узлов: {unmarked} — объекты созданы и есть в "
                f"каталоге, но план о них не знает")
        if manual:
            parts.append("Вручную: " + "; ".join(manual[:5]))
        # ok/failed — не украшение: classify_final судит по счётчикам, и
        # «partial» с пустыми счётчиками он превращает в «done». Незапомненный
        # узел — именно непройденная работа: объект создан, а план о нём не
        # знает, и повтор создаст его заново.
        failed = max(unmarked, _done_n - created - wired)
        status = "done" if not failed else ("partial" if created + wired else "failed")
        if failed:
            parts.append(f"Не выполнено шагов: {failed}")
        return {"status": status,
                "created": created, "wired": wired, "unmarked": unmarked,
                "ok": created + wired, "failed": failed,
                "manual": manual, "summary": " · ".join(parts)}
    finally:
        await release_accounts([_claimed_acc])


async def _exec_community_add_channel(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Ноды-комьюнити: создать канал (форум-топик) в ноде через Bot API.
    Выполняется в процессе бота (у mini_app нет bot-инстанса)."""
    from services import nodes_engine
    try:
        node_id = int(params.get("node_id"))
    except (TypeError, ValueError):
        return {"status": "failed", "summary": "⚠️ Канал ноды: не указан node_id"}
    names = (params.get("names") or ([params["name"]] if params.get("name") else []))[:20]
    await _declare_total_items(pool, op_id, len(names))
    # Повтор не должен создавать ВТОРОЙ комплект топиков: `create_forum_topic`
    # каждый раз выдаёт новый thread_id, одноимённые топики Телеграм не
    # склеивает, и `ON CONFLICT (node_id, tg_topic_id)` в фабрике не спасает.
    # Ключ — номер шага, а не имя: имена в списке могут повторяться, а позиция
    # в пакете устойчива (цикл всегда идёт по `names` в одном порядке).
    # Сбой чтения журнала — отказ (см. `completed_steps`), а не пустое
    # множество: неизвестность трактуем в пользу «уже сделано».
    _done_steps = await completed_steps(pool, op_id)
    if _done_steps:
        log.info("community_add_channel op=%d: повтор — %d каналов уже созданы",
                 op_id, len(_done_steps))
    created = 0
    # Топик создан, а отметка о нём не записалась. Такой случай нельзя просто
    # проглотить: повтор создаст этот топик второй раз (см. _exec_deploy_network,
    # где этот же счёт появился после ровно такого прогона «готово»).
    unmarked = 0
    failed_names = 0
    for _i, nm in enumerate(names):
        step = _i + 1
        if step in _done_steps:
            created += 1
            await _mark_progress(pool, op_id, created)
            continue
        if await _is_cancelled(pool, op_id):
            break
        res = await nodes_engine.create_community_channel(pool, bot, owner_id, node_id, str(nm))
        if not res:
            # Имя, на котором Телеграм отказал, обязано быть названо. Раньше
            # отказ не оставлял НИ СЛЕДА: сводка печатала «создано каналов 3»
            # из пяти, и какие два имени перезапускать — владелец не знал.
            # Строка цель не закрывает: повтор обязан попробовать это имя снова.
            failed_names += 1
            await _journal_error(
                pool, op_id, step, str(nm)[:128],
                "канал ноды не создан",
                log_ctx=f"[community_add_channel op={op_id}]",
                where="community_add_channel_error")
        if res:
            created += 1
            # Через общую дверь журнала, а не своим execute: по ЭТОЙ отметке
            # `completed_steps` выше решает, какие шаги повтор пропустит, а
            # создание топика необратимо.
            _marked = await _journal_done(
                pool, op_id, step, str(nm)[:128],
                f"topic_id={res.get('tg_topic_id')}")
            await _mark_progress(pool, op_id, created)
            if not _marked:
                unmarked += 1
                log.error(
                    "community_add_channel op=%d: отметка о созданном топике "
                    "«%s» не записалась — повтор создаст его второй раз "
                    "(потерь в этом проходе: %d)", op_id, str(nm)[:64], unmarked)
                if unmarked >= _MAX_UNMARKED_PER_PASS:
                    # Две потери в одном проходе — дверь не работает, и каждый
                    # следующий топик добавит к повтору ещё одну копию.
                    log.error(
                        "community_add_channel op=%d: журнал целей не пишет — "
                        "пачку останавливаем на %d-м имени", op_id, step)
                    break
            await asyncio.sleep(random.uniform(1.5, 3.5))
    _summary = f"🖥 Ноды: создано каналов {created}"
    if failed_names:
        # Честный счётчик: «создано 3» при пяти именах читалось как успех.
        _summary += f", не создано {failed_names} (имена — в журнале целей)"
    if unmarked:
        _summary += (f". Без отметки {unmarked} — повтор может создать их "
                     f"второй раз; остальные имена запустите заново")
    return {"status": "done" if created else "failed", "created": created,
            "fail": failed_names, "unmarked": unmarked, "summary": _summary}


def _community_hooks(pool: asyncpg.Pool, op_id: int):
    """Связь движка Community Builder с очередью: отмена из БАЗЫ, прогресс,
    общий счёт целей и пауза, которая замечает «Отменить»."""
    from services import community_builder as cb

    async def _progress(n: int) -> None:
        await _mark_progress(pool, op_id, n)

    async def _total(n: int) -> None:
        await _declare_total_items(pool, op_id, n)

    async def _cancelled() -> bool:
        return await _is_cancelled(pool, op_id)

    async def _pause(sec: float):
        return await cancellable_pause(pool, op_id, sec, where="community")

    return cb.Hooks(is_cancelled=_cancelled, progress=_progress,
                    declare_total=_total, pause=_pause)


async def _community_tg():
    """Bot API основного бота — тот же, что держит «Охрану чатов» в группе."""
    from config import BOT_TOKEN
    from services import community_builder as cb
    sess = aiohttp.ClientSession()
    return sess, cb.BotApiTelegram(sess, BOT_TOKEN)


async def _exec_community_create_group(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Community Builder: создать супергруппу-форум аккаунтом владельца, ввести
    основной бот администратором и привязать сообщество по шаблону.

    Необратимое создание отмечается строкой cb_create_receipts ДО вызова
    Telegram (см. services/community_builder); повтор после обрыва второй группы
    не делает. После создания ставит в очередь развёртывание (community_deploy),
    чей журнал cb_deploy_items уже держит идемпотентность тем и сообщений."""
    from services import account_manager
    from services import community_builder as cb
    from services import community_templates as ct
    from services import community_i18n as ci
    from services import community_translate as ctr
    from services import community_society as soc
    from services import operation_bus
    from services import brand_injection

    template_key = str(params.get("template_key") or "infragram_society")
    lang = ci.norm_lang(params.get("lang"))
    title = str(params.get("title") or "").strip()[:ct.MAX_CHAT_TITLE]
    about = str(params.get("description") or "").strip()[:ct.MAX_CHAT_DESCRIPTION]
    want_acc = params.get("account_id")

    receipt = await cb.create_receipt(pool, op_id)
    if receipt and receipt.get("status") == "created" and receipt.get("community_id"):
        # Повтор уже успешной операции: группа есть, добиваем только очередь
        # развёртывания (её постановка идемпотентна по времени).
        await operation_bus.submit(pool, owner_id, "community_deploy",
                                   {"community_id": int(receipt["community_id"])})
        return {"status": "done", "ok": 1,
                "summary": "🏛 Группа уже создана, развёртывание в очереди"}
    if receipt and not receipt.get("tg_chat_id"):
        # Строка 'creating' без chat_id — обрыв между вызовом и записью. Была ли
        # группа создана, неизвестно; второй раз не создаём.
        return {"status": "failed", "failed": 1,
                "summary": "🏛 Создание группы было прервано. Проверьте список групп в Telegram "
                           "и запустите создание заново, если группы нет."}

    # Шаблон (при необходимости переведённый на язык сообщества) готовим ДО
    # создания группы: сбой перевода не должен оставить пустую группу.
    tpl = await cb.get_template(pool, owner_id, template_key)
    if not tpl:
        return {"status": "failed", "failed": 1, "summary": "⚠️ Шаблон сообщества не найден"}
    config = None
    if lang and ci.community_lang(tpl) != lang:
        try:
            config = await ctr.translate_template(pool, owner_id, tpl, lang)
        except ct.ConfigError as e:
            return {"status": "failed", "failed": 1, "summary": f"⚠️ Перевод шаблона: {e}"}
    cfg = ct.validate_config(config or tpl)
    if not title:
        title = cfg["group"]["title"] or "Сообщество"

    # Аккаунт владельца: выбранный или здоровый из его пула (карантин уважаем).
    accounts = await resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(want_acc)] if want_acc else None,
        action_type="create_channel", respect_quarantine=True)
    if not accounts:
        return {"status": "failed", "failed": 1,
                "summary": "⚠️ Нет доступного аккаунта для создания группы. "
                           "Добавьте аккаунт или снимите карантин и повторите."}
    claimed = await try_claim_accounts([int(a["id"]) for a in accounts])
    acc = next((dict(a) for a in accounts if int(a["id"]) in set(claimed)), None)
    if not acc:
        return {"status": "requeue", "summary": "Аккаунт занят другой операцией — повторю позже"}

    sess, tg = await _community_tg()
    try:
        from config import BOT_TOKEN
        bot_id = int(str(BOT_TOKEN).split(":", 1)[0])
        try:
            me = await tg.call("getMe")
            bot_username = me.get("username") or ""
        except cb.TgError:
            bot_username = ""
        if not bot_username:
            return {"status": "failed", "failed": 1, "summary": "⚠️ Не удалось определить бота Infragram"}

        # Отметка создания ДО необратимого вызова.
        if not await cb.claim_create(pool, op_id, owner_id, int(acc["id"]), title):
            return {"status": "failed", "failed": 1, "summary": "🏛 Создание уже выполняется"}
        # Полоса из четырёх шагов: группа → форум и бот-админ → привязка →
        # очередь развёртывания. Создание идёт через несколько RPC Telegram и
        # занимает время — без движущейся полосы владелец не отличит работу от
        # зависания (см. _mark_progress).
        await _safe_execute(
            pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2", 4, op_id,
            log_ctx=f"[cb_create_group op={op_id}]")
        try:
            brand = await brand_injection.is_user_free_tier(pool, owner_id)
        except Exception:
            brand = False
        res = await account_manager.create_forum_supergroup(
            acc["session_str"], title, about=about, _acc=acc, brand_promo=brand)
        chat_id = res.get("channel_id") if isinstance(res, dict) else None
        if not chat_id or res.get("error"):
            await cb.settle_create(pool, op_id, error=str((res or {}).get("error") or "группа не создана"))
            return {"status": "failed", "failed": 1,
                    "summary": f"⚠️ Группа не создана: {str((res or {}).get('error') or 'ошибка Telegram')[:120]}"}
        # Супергруппа Telegram хранится как -100<channel_id> в Bot API.
        tg_chat_id = int(f"-100{chat_id}")
        await cb.settle_create(pool, op_id, tg_chat_id=tg_chat_id)
        await _mark_progress(pool, op_id, 1)

        if not res.get("forum"):
            # Форум не включился — без тем развернуть сообщество нельзя.
            await cb.settle_create(pool, op_id, tg_chat_id=tg_chat_id,
                                   error="форум-режим не включился")
            return {"status": "partial", "ok": 1, "failed": 1,
                    "summary": "🏛 Группа создана, но «Темы» не включились. Включите их в настройках "
                               "группы вручную, затем привяжите группу через «Проверить группу»."}

        admin = await account_manager.add_bot_as_forum_admin(
            acc["session_str"], chat_id, bot_username, _acc=acc)
        if not admin.get("ok"):
            await cb.settle_create(pool, op_id, tg_chat_id=tg_chat_id,
                                   error="бот не стал админом: " + str(admin.get("error"))[:120])
            return {"status": "partial", "ok": 1, "failed": 1,
                    "summary": "🏛 Группа создана, но бот не получил права администратора "
                               f"({str(admin.get('error'))[:80]}). Выдайте их вручную и привяжите группу."}
        await _mark_progress(pool, op_id, 2)

        chat_info = {"title": title, "description": about, "is_forum": True,
                     "created_by": "community_builder", "account_id": int(acc["id"])}
        com = await cb.create_community(pool, owner_id, tg_chat_id, template_key,
                                        chat_info=chat_info,
                                        overrides={"title": title, "description": about or None},
                                        config=config)
        await soc.kb_seed_from_config(pool, com["id"], com["config"])
        await cb.settle_create(pool, op_id, tg_chat_id=tg_chat_id, community_id=int(com["id"]))
        await _mark_progress(pool, op_id, 3)
        await operation_bus.submit(pool, owner_id, "community_deploy", {"community_id": int(com["id"])})
        await _mark_progress(pool, op_id, 4)
        return {"status": "done", "ok": 1, "community_id": int(com["id"]),
                "summary": f"🏛 Группа «{title}» создана, бот — администратор, развёртывание в очереди"}
    finally:
        await sess.close()
        await release_accounts([int(acc["id"])])


async def _exec_community_deploy(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Community Builder: развернуть/обновить инфраструктуру сообщества.

    Идемпотентность держит журнал `cb_deploy_items` (ключ элемента + отпечаток
    содержимого, занятие ключа ДО создания) — см. services/community_builder."""
    from services import community_builder as cb
    try:
        community_id = int(params.get("community_id"))
    except (TypeError, ValueError):
        return {"status": "failed", "summary": "⚠️ Сообщество: не указан id"}
    sess, tg = await _community_tg()
    try:
        from config import BOT_TOKEN
        bot_id = int(str(BOT_TOKEN).split(":", 1)[0])
        return await cb.run_deploy(
            pool, tg, owner_id=owner_id, community_id=community_id, op_id=op_id,
            bot_id=bot_id, hooks=_community_hooks(pool, op_id),
            only=params.get("only") or None, force_keys=params.get("force_keys") or None)
    finally:
        await sess.close()


async def _exec_community_publish(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Публикация материала сообщества; отметка «опубликовано» — до отправки."""
    from services import community_builder as cb
    sess, tg = await _community_tg()
    try:
        return await cb.run_publish(pool, tg, owner_id=owner_id, params=params,
                                    hooks=_community_hooks(pool, op_id), op_id=op_id)
    finally:
        await sess.close()


async def _exec_community_club_invites(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Персональные приглашения в закрытый клуб; строка приглашения — до ссылки."""
    from services import community_builder as cb
    sess, tg = await _community_tg()
    try:
        return await cb.run_club_invites(pool, tg, owner_id=owner_id, params=params,
                                         hooks=_community_hooks(pool, op_id))
    finally:
        await sess.close()


async def _node_members_already(pool, node_id: int) -> list[int]:
    """Кто в ноде УЖЕ состоит. Дверь идемпотентности оживления ноды.

    Вынесено в своё имя не ради красоты: реестр дверей
    (`tests/test_every_mutating_executor_is_idempotent.py`) узнаёт двери по
    тексту, и ключ по имени таблицы `community_node_members` совпадал бы и с
    `_exec_community_set_staff`, который эту таблицу только ЧИТАЕТ, чтобы знать
    кого промоутить. Там это не дверь, и реестр начал бы прятать настоящую
    находку. Имя функции такой двусмысленности не создаёт.
    """
    rows = await _safe_fetch(
        pool,
        "SELECT account_id FROM community_node_members WHERE node_id=$1",
        int(node_id), log_ctx=f"[node_members node={node_id}]")
    return sorted({int(r["account_id"]) for r in (rows or [])})


async def _exec_community_liven(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Оживить ноду флотом: N аккаунтов вступают в её супергруппу и становятся
    участниками. Дальше их поддерживает ghost_engine (это их подписка). Под
    губернатором. Роль по умолчанию 'member'."""
    from services import account_manager, nodes_engine
    try:
        node_id = int(params.get("node_id"))
    except (TypeError, ValueError):
        return {"status": "failed", "summary": "⚠️ Оживление: не указан node_id"}
    node = await _safe_fetchrow(
        pool, "SELECT tg_chat_id FROM community_nodes WHERE id=$1 AND owner_id=$2 AND is_active",
        node_id, owner_id)
    if not node:
        return {"status": "failed", "summary": "⚠️ Нода не найдена"}
    try:
        count = max(1, min(int(params.get("count") or 5), 50))
    except (TypeError, ValueError):
        count = 5
    # ДВЕРЬ ИДЕМПОТЕНТНОСТИ: кто в ноде уже состоит. Повтор прогона здесь норма
    # (деплой на каждом пуше возвращает операцию в очередь и гонит её с начала),
    # а вступление необратимо и лимитируемо. Без этой двери повтор делал до
    # пятидесяти настоящих joinChannel по чату, где флот уже сидит, и — хуже —
    # выбор аккаунтов шёл заново и мог взять ДРУГИЕ: владелец просил пять, а
    # после одного воскрешения в ноде оказывалось десять.
    #
    # Поэтому задача читается как «довести ноду ДО count», а не «вступить count
    # раз»: свои исключаются из выбора, а остаток считается от фактического
    # числа участников.
    _in_node = await _node_members_already(pool, node_id)
    _need = max(0, count - len(_in_node))
    if _need <= 0:
        return {"status": "done", "joined": 0,
                "summary": (f"🏛 Оживление ноды: в ней уже {len(_in_node)} "
                            f"аккаунтов флота из запрошенных {count} — "
                            f"вступать некому")}
    # Одна дверь к аккаунту (шаг №1 аудита): выбор через флуд-осознанный слой
    # вместо сырого random() — не берём аккаунт в кулдауне/мёртвый по статусу и
    # получаем полный транспорт (owner_id + cf_relay_url). min_trust=0.0 —
    # порог доверия здесь не вводим, меняем только «какой аккаунт безопасно взять».
    from services import resource_selector as _rsel
    accs = await _rsel.select_accounts(
        pool, owner_id, _need, min_trust_score=0.0,
        exclude_ids=_in_node or None)
    chat_id = int(node["tg_chat_id"])
    # Пригласительная ссылка через бота (он админ ноды) — так вступают и в
    # приватную только что созданную супергруппу (по id без access_hash нельзя).
    invite_link = None
    try:
        inv = await bot.create_chat_invite_link(chat_id=chat_id)
        invite_link = getattr(inv, "invite_link", None)
    except Exception as e:
        log.warning("_exec_community_liven invite link op=%d chat=%s: %s", op_id, chat_id, e)
    if not invite_link:
        return {"status": "failed",
                "summary": "⚠️ Оживление: бот не смог создать ссылку (нужен админ с правом приглашать)"}
    joined = 0
    busy = 0
    _done_n = 0
    for acc in (accs or []):
        if await _is_cancelled(pool, op_id):
            break
        # Полоса прогресса операции: без этой отметки done_items остаётся
        # нулём весь прогон и владелец видит «0 из N» всё время работы.
        await _mark_progress(pool, op_id, _done_n)
        _done_n += 1
        # Захват на КАЖДЫЙ аккаунт: вступает он своей живой сессией. Занятый
        # пропускаем, а не открываем на нём вторую сессию (AUTH_KEY_DUPLICATED).
        if not await try_claim_account(int(acc["id"])):
            busy += 1
            continue
        _claimed_acc = int(acc["id"])
        try:
            res = await account_manager.join_channel(
                acc["session_str"], invite_link, _acc=dict(acc))
        except Exception as e:
            log.debug("_exec_community_liven join op=%d acc=%s: %s", op_id, acc["id"], e)
            continue
        finally:
            # join_channel закрывает сессию сам — держать аккаунт дольше незачем.
            await release_accounts([_claimed_acc])
        if isinstance(res, dict) and (not res.get("error") or res.get("already_member")):
            # «Уже в чате» — тоже член сообщества: засчитываем, не теряем аккаунт.
            await nodes_engine.add_node_member(pool, node_id, int(acc["id"]), "member")
            joined += 1
            await _governed_sleep(pool, owner_id, random.uniform(20, 45))
    await _mark_progress(pool, op_id, _done_n)
    # Просили N аккаунтов, а свободных нашлось меньше — операция закончится с
    # полосой ниже ста процентов, и владелец должен прочитать почему, а не
    # гадать, оборвалась она или нет.
    # Нехватка считается от ОСТАТКА, а не от исходного count: часть ноды уже
    # набрана прошлым прогоном, и «нашлось 2 из 5» на доборе двоих было бы
    # неправдой.
    _short = len(accs or []) < _need
    return {"status": "done", "joined": joined,
            "summary": (f"🏛 Оживление ноды: вступило {joined} аккаунтов флота"
                        + (f" (в ноде было {len(_in_node)})" if _in_node else "")
                        + (f" · свободных аккаунтов нашлось {len(accs or [])} из {_need}"
                           if _short else "")
                        + (f" · пропущено занятых: {busy}" if busy else ""))}


async def _exec_community_set_staff(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Назначить участников-флот ноды модераторами/админами (роли): промоут в
    супергруппе через владельца ноды + запись роли. account_ids + role."""
    from services import account_manager, nodes_engine
    try:
        node_id = int(params.get("node_id"))
    except (TypeError, ValueError):
        return {"status": "failed", "summary": "⚠️ Роли: не указан node_id"}
    role = params.get("role")
    role = role if role in ("moderator", "admin") else "moderator"
    node = await _safe_fetchrow(
        pool, "SELECT tg_chat_id FROM community_nodes WHERE id=$1 AND owner_id=$2 AND is_active",
        node_id, owner_id)
    if not node:
        return {"status": "failed", "summary": "⚠️ Нода не найдена"}
    acc_ids = [int(x) for x in (params.get("account_ids") or []) if str(x).isdigit()]
    if not acc_ids:
        return {"status": "failed", "summary": "⚠️ Роли: не выбраны аккаунты"}
    # Промоутить может только владелец/админ супергруппы (с правом add_admins).
    # Берём аккаунт-члена ноды с ролью admin (это создатель супергруппы); только
    # если такого нет — откатываемся на любой активный (может не иметь прав).
    owner_acc = await _safe_fetchrow(
        pool, "SELECT a.id, a.session_str, a.device_model, a.system_version, a.app_version, "
        "a.lang_code, a.system_lang_code, a.proxy_id FROM community_node_members m "
        "JOIN tg_accounts a ON a.id=m.account_id "
        "WHERE m.node_id=$1 AND m.role='admin' AND a.is_active AND a.session_str IS NOT NULL "
        "ORDER BY m.joined_at LIMIT 1", node_id)
    if not owner_acc:
        # Одна дверь: фолбэк-промоутер — через флуд-осознанный выбор, а не первый
        # попавшийся по id (не берём аккаунт в кулдауне/мёртвый по статусу).
        from services import resource_selector as _rsel
        owner_acc = await _rsel.select_account(pool, owner_id, min_trust_score=0.0)
    if not owner_acc:
        return {"status": "failed", "summary": "⚠️ Роли: нет аккаунта-промоутера"}

    # Отказной захват: операция работает живой сессией этого аккаунта.
    # Без захвата он мог параллельно вести другую операцию (две сессии на
    # одном auth-key → AUTH_KEY_DUPLICATED).
    if not await try_claim_account(int(owner_acc["id"])):
        return {"status": "requeue",
                "summary": "⏳ Аккаунт занят другой операцией — попробуйте позже"}
    _claimed_acc = int(owner_acc["id"])

    try:
        chat_id = int(node["tg_chat_id"])
        promoted = 0
        # Провалы считаются наравне с успехами. Исход операции решает
        # `op_status.classify_final` по счётчикам, и по тем же счётчикам судят
        # предохранители (circuit breaker, пейсинг, детектор вспышек банов).
        # Промоут не проходит ровно там, где у промоутера нет прав или он под
        # ограничением, — то есть в момент, когда защита обязана увидеть сбой.
        failed_n = 0
        _done_n = 0
        for aid in acc_ids:
            if await _is_cancelled(pool, op_id):
                break
            # Полоса прогресса операции: без отметки done_items остаётся нулём
            # весь прогон, а между промоутами проходит 10–25 секунд.
            await _mark_progress(pool, op_id, _done_n)
            _done_n += 1
            target = await _safe_fetchrow(
                pool, "SELECT tg_user_id FROM tg_accounts WHERE id=$1 AND owner_id=$2", aid, owner_id)
            uid_tg = target["tg_user_id"] if target else None
            if not uid_tg:
                failed_n += 1
                continue
            try:
                ok = await account_manager.promote_to_admin(
                    owner_acc["session_str"], chat_id, int(uid_tg), _acc=dict(owner_acc),
                    ban_users=True, delete_messages=True, pin_messages=True,
                    add_admins=(role == "admin"))
                if ok:
                    await nodes_engine.add_node_member(pool, node_id, aid, role)
                    promoted += 1
                    await _governed_sleep(pool, owner_id, random.uniform(10, 25))
                else:
                    failed_n += 1
            except Exception as e:
                failed_n += 1
                # Не debug: отказ промоута — это либо нет прав у промоутера,
                # либо ограничение на аккаунте, и оба случая нужно видеть.
                log.warning("_exec_community_set_staff op=%d acc=%s: %s", op_id, aid, e)
        await _mark_progress(pool, op_id, _done_n)
        _tail = f", не удалось {failed_n}" if failed_n else ""
        return {"status": "done", "ok": promoted, "failed": failed_n,
                "promoted": promoted,
                "summary": f"🛡 Роли ноды: назначено {promoted} ({role}){_tail}"}
    finally:
        await release_accounts([_claimed_acc])


async def _exec_crosspost_run(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Связки 2c: прогнать кросспостинг — переслать новые посты по всем активным
    правилам владельца (crosspost_links). Под губернатором. Один прогон = одна
    сессия на аккаунт-форвардер (безопасно), курсор last_msg_id двигается вперёд.
    """
    from services import account_manager
    only_id = params.get("link_id")
    if only_id:
        links = await _safe_fetch(
            pool, "SELECT * FROM crosspost_links WHERE owner_id=$1 AND id=$2 AND enabled",
            owner_id, int(only_id))
    else:
        links = await _safe_fetch(
            pool, "SELECT * FROM crosspost_links WHERE owner_id=$1 AND enabled "
            "ORDER BY COALESCE(last_run_at, to_timestamp(0)) ASC LIMIT 50", owner_id)
    if not links:
        return {"status": "done", "summary": "🔁 Кросспостинг: активных правил нет"}
    total_fwd = 0
    runs = 0
    _done_n = 0
    for lk in links:
        if await _is_cancelled(pool, op_id):
            break
        # Полоса прогресса операции: без этой отметки done_items остаётся
        # нулём весь прогон и владелец видит «0 из N» всё время работы.
        await _mark_progress(pool, op_id, _done_n)
        _done_n += 1
        acc = None
        if lk.get("account_id"):
            acc = await _safe_fetchrow(
                pool, "SELECT id, session_str, device_model, system_version, app_version, "
                "lang_code, system_lang_code, proxy_id FROM tg_accounts "
                "WHERE id=$1 AND owner_id=$2 AND is_active AND session_str IS NOT NULL",
                lk["account_id"], owner_id)
        if not acc:
            # Одна дверь: фолбэк-аккаунт для связки — через флуд-осознанный выбор
            # (не берём кулдаун/мёртвый по статусу), а не первый по id.
            from services import resource_selector as _rsel
            acc = await _rsel.select_account(pool, owner_id, min_trust_score=0.0)
        if not acc:
            continue
        # Захват на КАЖДУЮ связку: аккаунт здесь свой у каждой ссылки, поэтому
        # держим его ровно на время пересылки, а не на весь прогон.
        if not await try_claim_account(int(acc["id"])):
            log.info("_exec_crosspost_run: аккаунт %s занят — связка %s пропущена",
                     acc["id"], lk.get("id"))
            continue
        _claimed_acc = int(acc["id"])

        # Курсор двигаем ПОСЛЕ КАЖДОГО поста, а не по возврату пересылки.
        #
        # Пачка — до 20 постов с человеческими паузами, то есть минута-полторы
        # работы. Перезапуск контейнера случается на КАЖДОМ деплое рабочей
        # ветки, и раньше он приходился ровно на эту минуту так: посты уже
        # уехали в целевой канал, а курсор остался на месте, потому что его
        # записывали одной строкой в конце. Следующий прогон пересылал те же
        # посты ВТОРОЙ РАЗ — подписчики видели дубли, а Telegram видел повтор
        # одинакового содержимого с одного аккаунта.
        #
        # Защиты от повтора у этого исполнителя нет и не нужно: курсор связки
        # и ЕСТЬ его журнал — но только если он двигается по ходу работы.
        _lk_id = lk["id"]

        async def _advance_cursor(msg_id: int, _link_id=_lk_id) -> None:
            await _safe_execute(
                pool,
                "UPDATE crosspost_links "
                "   SET last_msg_id = GREATEST(COALESCE(last_msg_id, 0), $1), "
                "       forwarded_total = forwarded_total + 1 "
                " WHERE id = $2",
                int(msg_id), _link_id)

        try:
            res = await account_manager.forward_new_posts(
                acc["session_str"], lk["source_channel_id"], lk["target_channel_id"],
                since_msg_id=int(lk["last_msg_id"] or 0), _acc=dict(acc),
                on_forwarded=_advance_cursor)
        except Exception as e:
            log.debug("_exec_crosspost_run link=%s: %s", lk.get("id"), e)
            continue
        finally:
            # forward_new_posts закрывает сессию сам — держать аккаунт дольше незачем.
            await release_accounts([_claimed_acc])
        fwd = int(res.get("forwarded") or 0)
        total_fwd += fwd
        runs += 1
        # Счётчик пересланного и курсор уже подняты колбэком, поэтому здесь
        # только отметка прогона и подстраховка курсора для ветки «связка
        # новая»: там пересылки не было, но курсор надо поставить на «сейчас».
        await _safe_execute(
            pool, "UPDATE crosspost_links "
            "   SET last_msg_id = GREATEST(COALESCE(last_msg_id, 0), $1), "
            "       last_run_at = now() WHERE id=$2",
            int(res.get("last_msg_id") or lk["last_msg_id"] or 0), lk["id"])
        if fwd:
            await _governed_sleep(pool, owner_id, random.uniform(5, 12))
    await _mark_progress(pool, op_id, _done_n)
    return {"status": "done", "forwarded": total_fwd, "rules": runs,
            "summary": f"🔁 Кросспостинг: переслано {total_fwd} по {runs} правил."}


async def _exec_promote_all_admins(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Назначить все аккаунты пользователя администраторами указанного канала.

    Использует сессию owner_acc_id как учётную запись с правами admin, которая
    повышает остальные аккаунты. Аккаунты должны уже быть участниками канала.
    """
    from services import account_manager
    from database import db as _db

    owner_acc_id = int(params.get("owner_acc_id", 0))
    channel_id = int(params.get("channel_id", 0))

    if not owner_acc_id or not channel_id:
        return {"status": "failed", "summary": "⚠️ promote_all_admins: не указаны owner_acc_id или channel_id"}

    owner_acc = await _db.get_account_for_telethon(pool, owner_acc_id, owner_id)
    if not owner_acc:
        return {"status": "failed", "summary": "⚠️ promote_all_admins: аккаунт-администратор не найден"}

    accounts = await _safe_fetch(
            pool,
        "SELECT id, phone, first_name, tg_user_id FROM tg_accounts "
        "WHERE owner_id=$1 AND is_active=TRUE AND tg_user_id IS NOT NULL AND id != $2",
        owner_id, owner_acc_id,
    )
    if not accounts:
        return {"status": "done", "ok": 0, "fail": 0, "summary": "👑 Нет других аккаунтов для назначения"}

    # Отказной захват: операция работает живой сессией этого аккаунта.
    # Без захвата он мог параллельно вести другую операцию (две сессии на
    # одном auth-key → AUTH_KEY_DUPLICATED).
    if not await try_claim_account(int(owner_acc["id"])):
        return {"status": "requeue",
                "summary": "⏳ Аккаунт занят другой операцией — попробуйте позже"}
    _claimed_acc = int(owner_acc["id"])

    try:

        n = len(accounts)
        await _safe_execute(
                pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", n, op_id)

        ok_count = 0
        fail_count = 0
        # Причина каждого отказа — в журнал операции и в итог. Раньше отказ был
        # голым False: «Ошибок: 42» без единого слова, почему, и владелец не мог
        # отличить «аккаунт не вступил в канал» от «у канала кончились места
        # админа» (Telegram держит их около 50).
        _why_ru = {
            "not_participant": "аккаунт не состоит в канале — сначала вступление",
            "no_add_admins": "у аккаунта-владельца нет права «Назначать админов»",
            "rights_forbidden": "аккаунт-владелец не может передать эти права — "
                                "админ выдаёт только те права, что есть у него самого",
            "admins_too_much": "у канала закончились места админа (лимит Telegram)",
            "flood": "Telegram попросил паузу",
        }
        _reasons: dict = {}
        _stop_reason = ""
        _not_reached = 0
        # Повтор (перезапуск на деплое, сброс зависшей) не промоутит заново
        # тех, кому права уже выданы: каждый лишний EditAdmin — запрос
        # промоутера, самого ценного аккаунта, к паузе Telegram.
        _done_before = await completed_targets(pool, op_id)

        for idx, acc in enumerate(accounts):
            if _stop_reason:
                _not_reached += 1
                continue
            if await _is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": ok_count,
                    "fail": fail_count,
                    "summary": f"Отменено. Назначено: {ok_count}/{n}",
                }
            _target = acc.get("phone") or f"акк #{acc['id']}"
            if _target in _done_before:
                ok_count += 1
                await _safe_execute(
                    pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue
            try:
                ok, _why = await account_manager.promote_to_admin_ex(
                    owner_acc["session_str"], channel_id, acc["tg_user_id"],
                    _acc=dict(owner_acc), pool=pool,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("_exec_promote_all_admins op=%d acc=%s: %s", op_id, acc.get("id"), exc)
                ok, _why = False, "error"
            if ok:
                ok_count += 1
                await _journal_done(
                    pool,
                    op_id,
                    idx + 1,
                    _target,
                    "права выданы")
            else:
                fail_count += 1
                _txt = _why_ru.get(_why, "не удалось выдать права")
                _reasons[_txt] = _reasons.get(_txt, 0) + 1
                await _journal_write(
                    pool, "INSERT INTO operation_log(op_id, step_num, target, status, message) "
                    "VALUES($1,$2,$3,'error',$4)", op_id, idx + 1, _target, _txt)
                # Дальше этот отказ повторится у всех остальных — не жжём
                # запросы промоутера, а честно говорим, сколько не дошло.
                if _why in ("no_add_admins", "rights_forbidden", "admins_too_much", "flood"):
                    _stop_reason = _txt

            await _safe_execute(
                    pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            if idx < n - 1 and not _stop_reason:
                # межаккаунтный темп под губернатором (давление флота тормозит)
                await asyncio.sleep(await _governed_delay(pool, owner_id, 2.0))

        summary = (
            f"👑 Назначение администраторов канала\n"
            f"✅ Успешно: {ok_count}/{n}"
            + (f"\n⚠️ Ошибок: {fail_count}" if fail_count else "")
            + "".join(f"\n  • {t}: {c}" for t, c in _reasons.items())
            + (f"\n⏸ Не дошла очередь: {_not_reached} — остановлено: {_stop_reason}"
               if _not_reached else "")
        )
        if _not_reached:
            await _safe_execute(
                pool, "UPDATE operation_queue SET done_items=total_items WHERE id=$1", op_id)
        return {"status": "done", "ok": ok_count, "fail": fail_count, "total": n, "summary": summary}
    finally:
        await release_accounts([_claimed_acc])


# ── Накрутка: просмотры, реакции, сторис ─────────────────────────────────────


async def _no_accounts_summary(pool, owner_id: int, op_class: str | None,
                               include_ids=None) -> str:
    """«Нет доступных аккаунтов» — и почему: сколько аккаунтов какой состояние
    не пустило в операцию этого класса (`account_clearance`). Без причины
    владелец видел пустой отказ, хотя аккаунты у него есть — просто их
    состояние эту операцию не позволяет."""
    base = "⚠️ Нет доступных аккаунтов"
    try:
        from services import account_clearance as _clear

        why = await _clear.explain_unavailable(pool, owner_id, op_class, include_ids)
    except Exception:
        log_exc_swallow(log, "op_worker: объяснение отказа по аккаунтам не собрано")
        why = ""
    return base + ("\n" + why if why else "")


async def _filter_quarantined_accounts(
    pool: asyncpg.Pool, op_id: int, accounts: list, *, op_class: str | None = None,
) -> tuple[list, int]:
    """Отсеять аккаунты под риск-пульсом (is_account_quarantined) ПЕРЕД действием.

    `op_class` — класс операции по риску (`account_clearance`). Тихим
    операциям (просмотр, реакция, вступление, выход) карантин не мешает: это
    ровно то «отлёживание», которое аккаунту после ограничения и нужно, и они
    не ведут к новым ограничениям. Для них фильтр ничего не отсеивает.

    Возвращает (оставшиеся_аккаунты, пропущено_шт). Fail-open: если ВСЕ в карантине —
    возвращаем исходный список (лучше рискнуть, чем обнулить операцию); ошибка проверки
    тоже не блокирует ядро. Общий гейт для boost/action-исполнителей по реальным
    аккаунтам — действие с флагнутого аккаунта = быстрый бан.
    """
    from services import account_clearance as _clear

    if _clear.quarantine_allows(op_class):
        return accounts, 0
    try:
        # ОДИН запрос на весь список, а не по запросу на аккаунт: гейт стоит
        # перед каждой массовой операцией, и на флоте в 200 аккаунтов поштучная
        # проверка давала 200 round-trip подряд ПЕРЕД действием.
        quarantined = await _infra_mem.quarantined_accounts(
            pool, [a["id"] for a in accounts])
        kept = [a for a in accounts if int(a["id"]) not in quarantined]
    except Exception:
        log_exc_swallow(log, f"quarantine filter failed op={op_id}")
        return accounts, 0
    if kept and len(kept) != len(accounts):
        skipped = len(accounts) - len(kept)
        log.info("op=%d: пропущено %d аккаунтов в карантине (риск-пульс)", op_id, skipped)
        return kept, skipped
    return accounts, 0


async def _budget_remaining(pool: asyncpg.Pool, account_ids: list) -> dict:
    """Остаток суточного бюджета риск-действий по аккаунтам (None — без лимита).

    Fail-open: сбой учёта → {} (ограничивают только собственные лимиты операции).
    """
    try:
        from services import account_budget as _abudget
        return await _abudget.remaining_bulk(pool, account_ids)
    except Exception:
        log_exc_swallow(log, "budget remaining lookup failed")
        return {}


async def _record_budget_actions(pool: asyncpg.Pool, owner_id: int, account_id: int,
                                 action: str, n: int = 1, *, result: str = "ok",
                                 operation_id: int | None = None) -> None:
    """Учесть риск-действия аккаунта в суточном бюджете. Никогда не бросает."""
    try:
        from services import account_budget as _abudget
        await _abudget.record_actions(pool, owner_id, account_id, action, n,
                                      result=result, operation_id=operation_id)
    except Exception:
        log_exc_swallow(log, f"budget record failed acc={account_id}")


async def _filter_over_budget_accounts(
    pool: asyncpg.Pool, op_id: int, accounts: list
) -> tuple[list, int]:
    """Отсеять аккаунты, исчерпавшие суточный лимит риск-действий (накрутка тоже
    нагружает аккаунт: вступление/реакция/просмотр — риск-действия). Без лимита
    один аккаунт за день участвует во множестве накруток — сверхчеловеческая
    активность и сигнатура фермы. Fail-open: сбой проверки не блокирует ядро; если
    ВСЕ исчерпали лимит — возвращаем пусто (вызывающий отложит операцию)."""
    try:
        from services import account_budget as _abudget
        within, over = await _abudget.filter_within_budget(
            pool, [int(a["id"]) for a in accounts])
    except Exception:
        log_exc_swallow(log, f"budget filter failed op={op_id}")
        return accounts, 0
    if not over:
        return accounts, 0
    _within = set(within)
    kept = [a for a in accounts if int(a["id"]) in _within]
    log.info("op=%d: пропущено %d аккаунтов, исчерпавших суточный лимит действий",
             op_id, len(accounts) - len(kept))
    return kept, len(accounts) - len(kept)


async def _filter_unwarmed_fresh_accounts(
    pool: asyncpg.Pool, op_id: int, accounts: list
) -> tuple[list, int]:
    """Не пускать в накрутку СВЕЖЕДОБАВЛЕННЫЕ и НИ РАЗУ не прогретые аккаунты.

    Аккаунт, добавленный минуты назад и сразу пошедший накручивать подписчиков/
    реакции, — «мёртвый» паттерн (никакой истории поведения). Порог мягкий и
    env-настраиваемый (BOOST_MIN_ACCOUNT_AGE_HOURS, по умолчанию 1ч), 0 —
    выключить. Бьёт ТОЧЕЧНО: отсеиваются только (added_at свежий И last_warmup_at
    IS NULL) — прогретый или поживший аккаунт проходит. Fail-open: сбой/нет данных
    → все проходят (не обнуляем операцию)."""
    import os as _os_age
    try:
        _min_h = float(_os_age.getenv("BOOST_MIN_ACCOUNT_AGE_HOURS", "1"))
    except (TypeError, ValueError):
        _min_h = 1.0
    if _min_h <= 0 or not accounts:
        return accounts, 0
    try:
        rows = await pool.fetch(
            "SELECT id FROM tg_accounts WHERE id = ANY($1::bigint[]) "
            "AND last_warmup_at IS NULL "
            "AND added_at > now() - make_interval(mins => $2)",
            [int(a["id"]) for a in accounts], int(_min_h * 60),
        )
    except Exception:
        log_exc_swallow(log, f"unwarmed-fresh filter failed op={op_id}")
        return accounts, 0
    fresh = {int(r["id"]) for r in (rows or [])}
    if not fresh:
        return accounts, 0
    kept = [a for a in accounts if int(a["id"]) not in fresh]
    log.info("op=%d: пропущено %d свежих непрогретых аккаунтов (накрутка требует прогрева)",
             op_id, len(accounts) - len(kept))
    return kept, len(accounts) - len(kept)


# Сколько раз инвайт вправе продолжить сам себя. Аудитория в 2000 целей при
# консервативном суточном лимите растягивается на дни — но бесконечно хвост
# продлеваться не должен, иначе забытая операция будет жить месяцами.
_MAX_INVITE_CHAIN = 14

# Защита промоутера: промоут-трюк делает по ДВА EditAdmin на цель (выдать+снять
# админку). Сотни EditAdmin подряд ОДНИМ аккаунтом за прогон — прямая дорога к
# бану именно промоутера, на котором держится выдача прав всему флоту. Поэтому
# трюк за один прогон берёт не больше этого числа целей; остаток уходит в
# фолбэк-ссылку/следующий прогон (цепочка инвайта всё равно продолжается днями).
# Env override — чтобы владелец мог поднять под свой риск-профиль.
try:
    _PROMOTE_TRICK_MAX_PER_RUN = max(
        1, int(os.getenv("INVITE_PROMOTE_TRICK_MAX_PER_RUN", "40")))
except (TypeError, ValueError):
    _PROMOTE_TRICK_MAX_PER_RUN = 40

# Потолок пула целей, читаемых из источника за одну операцию инвайта. Прежние
# 2000 были зашиты в каждый запрос и служили одновременно потолком и причиной
# ложного тупика «все уже приглашены» (дедуп применялся ПОСЛЕ усечения). Остаток
# уезжает в продолжение (_schedule_invite_continuation), так что больший пул —
# это то, что цепочке нужно дотягивать.
_INVITE_AUDIENCE_CAP = 20000


def _row_to_ref(row) -> tuple:
    """Строка источника аудитории → (цель, ключ источника).

    Одна функция на все источники: у них разные колонки, но одинаковый контракт —
    '@username' | numeric id | '+phone' и метка источника для interleave_by_source.
    (None, None) — строка не даёт годной цели.
    """
    r = dict(row)
    skey = r.get("source_username") or r.get("source_id") or r.get("bot_id")
    uname = r.get("username")
    if uname:
        return "@" + str(uname).lstrip("@"), skey
    for col in ("tg_user_id", "user_id"):
        if r.get(col):
            return r[col], skey
    ph = r.get("phone")
    if ph:
        ph = str(ph).strip()
        return (ph if ph.startswith("+") else "+" + ph), skey
    return None, None


async def _schedule_invite_continuation(
    pool, owner_id: int, params: dict, users: list, phones: list, chain: int
) -> "int | None":
    """Поставить продолжение инвайта на завтра. Возвращает op_id или None.

    Цели передаются ЯВНЫМ списком, а не источником: повторное чтение источника
    захватило бы и тех, кого уже пригласили. Через шину (`operation_bus.submit`),
    а не прямым INSERT — продолжение обязано проходить те же проверки, что и
    обычный запуск.

    Никогда не бросает: продолжение — улучшение, а не обязательство, и его сбой
    не должен превращать успешный прогон в проваленный.
    """
    import datetime as _dt
    try:
        nxt = dict(params)
        nxt.pop("parse_run_id", None)
        nxt["source"] = "import_list"          # аудитория уже зафиксирована
        nxt["user_refs"] = users
        nxt["phones"] = phones
        nxt["invite_chain"] = chain
        # Завтра сразу после полуночи UTC: суточные счётчики считаются по
        # CURRENT_DATE, значит именно тогда лимиты и обновятся.
        when = (_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(days=1)).replace(
            hour=0, minute=10, second=0, microsecond=0)
        from services import operation_bus as _obus
        return await _obus.submit(
            pool, owner_id, "mass_invite", nxt,
            total_items=len(users) + len(phones),
            scheduled_for=when.isoformat(),
            label=f"Инвайт → {params.get('group', '')} (продолжение {chain})",
            # Тарифный гейт продолжение НЕ проходит, и это принципиально: цели
            # здесь — остаток УЖЕ принятой операции, а разбиение по дням наша
            # внутренняя механика (суточный лимит на аккаунт), а не новая покупка.
            # С включённым гейтом хвост аудитории молча переставал приглашаться
            # после первого дня — проверено на живой базе: submit падал с
            # PlanRequiredError, ошибка глоталась, продолжение не создавалось.
            # Новую работу так не начать: сюда попадают только те цели, что
            # операция уже взяла в работу.
            bypass_plan_check=True,
        )
    except Exception as exc:
        # Не тихо: остаток аудитории остаётся неприглашённым, и это должно быть
        # видно в логах, а не только по косвенным признакам.
        log.warning("mass_invite: продолжение не поставлено (owner=%s): %s", owner_id, exc)
        return None


# Сколько раз Strike вправе сам себя переповторить в режиме настойчивой эскалации.
# Реальные тейкдауны идут ВО ВРЕМЕНИ (площадка/модерация реагирует не мгновенно):
# давим повторно, пока цель не снята или пока не исчерпан лимит попыток. Каждый
# круг разнесён на часы — и чтобы дать площадке отреагировать, и чтобы аккаунты
# успевали остыть между заходами.
_MAX_STRIKE_CHAIN = 4
_STRIKE_CONTINUATION_HOURS = 12


async def _schedule_strike_continuation(
    pool, owner_id: int, params: dict, chain: int
) -> "int | None":
    """Поставить следующий заход Strike через ~12ч (настойчивая эскалация).

    Через шину (operation_bus.submit), а не прямым INSERT — заход обязан проходить
    те же проверки, что обычный запуск. Никогда не бросает: эскалация — улучшение,
    её сбой не должен ронять успешный прогон. Аккаунты НЕ фиксируем (account_ids
    сбрасываем) — каждый заход берёт свежий здоровый флот; force=True, т.к. это
    сознательный повтор по уже принятой цели, а не новая покупка.
    """
    import datetime as _dt
    try:
        nxt = dict(params)
        nxt.pop("account_ids", None)     # свежий выбор флота на каждый заход
        nxt["persist"] = True
        nxt["strike_chain"] = chain
        nxt["force"] = True              # обойти restrike-guard: это и есть повтор
        when = _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(
            hours=_STRIKE_CONTINUATION_HOURS)
        from services import operation_bus as _obus
        return await _obus.submit(
            pool, owner_id, "strike", nxt,
            total_items=1,
            scheduled_for=when.isoformat(),
            label=f"Массовые жалобы → {params.get('target', '')} (эскалация {chain})",
            bypass_plan_check=True,
        )
    except Exception as exc:
        log.warning("strike: эскалация не поставлена (owner=%s): %s", owner_id, exc)
        return None


async def _premium_filter_accounts(
    pool: asyncpg.Pool, op_id: int, accounts: list, premium_only: bool
) -> tuple[list, int]:
    """Отфильтровать аккаунты по признаку Premium (если запрошено).

    Не проваливает операцию, если часть аккаунтов не Premium — просто
    исключает их из списка. Возвращает (отфильтрованные_аккаунты, пропущено_шт).
    """
    if not premium_only:
        return accounts, 0
    from services import account_manager

    filtered = []
    skipped = 0
    for acc in accounts:
        if await _is_cancelled(pool, op_id):
            break
        try:
            is_prem = await account_manager.is_premium_account(acc["session_str"], dict(acc))
        except Exception as e:
            log.warning('is_premium_account check failed: %s', e)
            is_prem = False
        if is_prem:
            filtered.append(acc)
        else:
            skipped += 1
    return filtered, skipped


# ── Инвайтер ──────────────────────────────────────────────────────────────────

# Дедуп уже-приглашённых: повторный прогон по той же группе не должен снова тыкать
# тех, кого уже обрабатывали — это сжигает суточный лимит и растит PeerFlood.
# Ключ — (владелец, нормализованная группа). Пишем цели, которые РЕАЛЬНО отдали
# движку (успех/отказ равно «уже трогали» — повторно поке не подлежат).
_INVITE_LOG_DDL = (
    "CREATE TABLE IF NOT EXISTS invite_target_log("
    "owner_id BIGINT NOT NULL, group_key TEXT NOT NULL, target TEXT NOT NULL, "
    "op_id BIGINT, created_at TIMESTAMPTZ DEFAULT now(), "
    "PRIMARY KEY(owner_id, group_key, target))"
)


async def _load_invited_targets(pool, owner_id: int, group_key: str) -> set:
    """Кого уже приглашали в эту группу.

    ЧТО БЫЛО. Сбой чтения давал пустой набор, беззвучно (`log_exc_swallow`), с
    объяснением «лучше не дедупить, чем сорвать инвайт». Пустой набор означает
    «в эту группу ещё никого не звали», то есть операция зовёт ВСЮ аудиторию
    заново — тех же людей второй раз. Инвайт — самая баноопасная операция
    продукта, а повторное приглашение тем же людям — прямая дорога к
    PEER_FLOOD и бану флота. Один сетевой блип до базы стоил ровно этого, и
    следа не оставалось вообще: ни строки владельцу, ни счётчика.

    ЧТО ТЕПЕРЬ. Один повтор (блип — самая частая причина), а если журнал так и
    не прочитался — отказ, как у остальных дверей идемпотентности
    (`_journal_fetch`): операция уходит на обычный повтор с отсрочкой и
    позовёт людей позже, ровно один раз. Отсрочка дешевле второго приглашения.
    Отказ виден счётчиком, который входит в набор защитных сбоев и доходит до
    владельца словами.

    Когда владелец сам снял дедуп (`skip_invited=False`), эта функция не
    зовётся — выбор «звать всех» остаётся за ним.
    """
    last: Exception | None = None
    for _attempt in (1, 2):
        try:
            await pool.execute(_INVITE_LOG_DDL)
            rows = await pool.fetch(
                "SELECT target FROM invite_target_log WHERE owner_id=$1 AND group_key=$2",
                owner_id, group_key,
            )
            # Ключи нормализованные: '@Ivan' и '@ivan' — один человек, и Telegram
            # матчит username именно так. Сырое сравнение строк давало второй инвайт
            # в ту же группу тому, кто попал в аудиторию из двух парсингов с разным
            # регистром (в реестре «не приглашать» это уже было учтено, здесь — нет).
            from services.contact_opt_out import compare_key as _ck
            return {_ck(r["target"]) for r in (rows or [])}
        except Exception as e:
            last = e
            if _attempt == 1:
                log.warning(
                    "invite dedup: журнал приглашений не прочитан (owner=%s), "
                    "повторяю", owner_id)
                await asyncio.sleep(_JOURNAL_READ_RETRY_DELAY_S)
    log.error(
        "invite dedup: журнал приглашений НЕ ПРОЧИТАН (owner=%s, group=%s, %s) "
        "— операция отложена на повтор, иначе позвала бы людей второй раз",
        owner_id, group_key, last,
    )
    _reliability_metric("infragram_invite_dedup_read_failures_total", where="mass_invite")
    raise JournalUnreadable(
        "журнал приглашений недоступен, прогон отложен до повтора") from last


async def _journal_done(pool, op_id: int, step_num: int, target,
                        message: "str | None" = None,
                        acc_id: "int | None" = None) -> bool:
    """Записать УСПЕШНО обработанную цель в журнал операции.

    Журнал целей — не отчёт, а основание идемпотентности: полтора десятка
    исполнителей читают его перед работой (`completed_targets`,
    `completed_steps`, `settled_targets`) и пропускают цели, которые там уже
    закрыты. Повтор операции видит и журнал предка (`journal_op_ids`).

    Поэтому ПОТЕРЯННАЯ строка успеха — это не «неполный отчёт», а повторное
    РЕАЛЬНОЕ действие на следующей попытке: второй пост в канал, который его уже
    получил, второе одинаковое сообщение живому человеку, второй комплект
    созданных каналов. А записывалась она через `_safe_execute`, который сбой
    глотает и возвращает 'ERROR': двадцать с лишним мест теряли такую строку
    молча, и узнать об этом было негде.

    Одна повторная попытка на месте (типовая причина мгновенная: занятый пул,
    блокировка), затем log.error и счётчик. Операцию не роняем — цель уже
    обработана, падать поздно; но потеря обязана быть видна снаружи.
    """
    for _attempt in (1, 2):
        try:
            # acc_id — кто сделал цель (schema_v396): итог по аккаунту на экране.
            await pool.execute(
                "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id) "
                "VALUES($1,$2,$3,'ok',$4,$5)",
                int(op_id), int(step_num), (None if target is None else str(target)),
                message, (int(acc_id) if acc_id else None),
            )
            return True
        except asyncio.CancelledError:
            _note_protective_write_cancelled(
                "journal_success", f"[op={op_id}]",
                "строка успеха потеряна, следующая попытка сделает эту цель "
                "второй раз")
            raise
        except Exception as exc:
            if _attempt == 1:
                log.warning(
                    "журнал op=%s: строка успеха для %r не записана (%s), повторяю",
                    op_id, target, str(exc)[:120])
                await asyncio.sleep(0.3)
                continue
            log.error(
                "журнал op=%s: СТРОКА УСПЕХА ПОТЕРЯНА для %r — следующая "
                "попытка сделает эту цель второй раз", op_id, target)
            _reliability_metric("infragram_journal_write_failures_total")
            return False
    return False


async def _journal_error(pool, op_id: int, step_num: int, target,
                         message: str, log_ctx: str = "", where: str = "") -> None:
    """Записать УПАВШУЮ цель в журнал операции.

    Зачем отдельная дверь рядом с `_journal_done`: до неё в журнал попадали
    почти только успехи, и состояние «ошибка» у целого ряда массовых операций
    не возникало ВОВСЕ. Владелец видел сводку «ошибок: 7» и не мог узнать,
    КАКИЕ семь объектов не исправлены: срез целей в карточке операции, срез
    очереди «с упавшими целями» и выгрузка по целям читают журнал, а не сводку.

    Строка об ошибке — НЕ основание идемпотентности. Цель закрывают только
    успехи (`_journal_done` → `completed_targets`), иначе повторный прогон
    пропустил бы объект, который как раз и НЕ исправлен. Поэтому здесь
    `_journal_write` (громкая потеря, но без закрытия цели) и замок
    `WHERE NOT EXISTS`: докатка оборвавшейся операции иначе удвоила бы строки.
    """
    await _journal_write(
        pool,
        """INSERT INTO operation_log(op_id, step_num, target, status, message)
           SELECT $1::int,$2::int,$3::text,'error',$4::text WHERE NOT EXISTS (
               SELECT 1 FROM operation_log
                WHERE op_id=$1 AND step_num=$2 AND target=$3
                  AND status='error' AND message=$4)""",
        int(op_id), int(step_num), (None if target is None else str(target)),
        str(message).lstrip("❌ ").strip()[:500] or "ошибка без описания",
        log_ctx=log_ctx or f"[op={op_id}]", where=where or "journal_error",
    )


async def _record_invited_targets(pool, owner_id: int, group_key: str, op_id: int, targets) -> bool:
    """Запомнить обработанные цели. True — запись подтверждена базой.

    Операцию не роняет (дедуп — защита на БУДУЩЕЕ, в текущем прогоне цели
    держит набор в памяти), но и молчать нельзя: пока эта запись считалась
    «best-effort» и возвращала None, потеря выглядела как успех. А потеря здесь
    значит, что СЛЕДУЮЩИЙ прогон пригласит тех же людей второй раз — для самой
    баноопасной операции продукта это прямой путь к PeerFlood и бану аккаунтов.

    Одна повторная попытка здесь же: типовая причина — мгновенная (занятый пул,
    блокировка на DDL), и она проходит сама. Если и вторая не удалась, вызывающий
    узнаёт об этом по False и переносит цели в следующую запись.
    """
    uniq = {str(t) for t in targets if t is not None}
    if not uniq:
        return True
    for _attempt in (1, 2):
        try:
            await _invite_log_insert(pool, owner_id, group_key, op_id, uniq)
            return True
        except asyncio.CancelledError:
            _note_protective_write_cancelled(
                "invite_dedup", f"[op={op_id}]",
                "предзапись инвайта потеряна, следующий прогон может "
                "пригласить тех же людей второй раз")
            raise
        except Exception:
            if _attempt == 1:
                log.warning(
                    "invite dedup: запись %d целей не удалась, повторяю", len(uniq))
                await asyncio.sleep(0.5)
                continue
            # Громко: тихий лог здесь стоил бы повторного приглашения людей,
            # которых уже приглашали, и счёт пришёл бы банами аккаунтов.
            log.error(
                "invite dedup: ЗАПИСЬ ПОТЕРЯНА, op=%s owner=%s целей=%d — "
                "следующий прогон может пригласить их повторно",
                op_id, owner_id, len(uniq))
            _reliability_metric(
                "infragram_invite_dedup_write_failures_total", op_type="mass_invite")
            return False
    return False


async def _invite_log_insert(pool, owner_id: int, group_key: str, op_id: int,
                             uniq: set) -> None:
    """Сама запись дедупа — отдельно, чтобы попытку можно было повторить."""
    await pool.execute(_INVITE_LOG_DDL)
    # Один запрос вместо N: прогон на 2000 успешных целей давал 2000
    # round-trip'ов в конце операции — минуты ожидания на ровном месте и
    # окно, в котором падение процесса теряло ВЕСЬ дедуп прогона.
    await pool.execute(
        "INSERT INTO invite_target_log(owner_id, group_key, target, op_id) "
        "SELECT $1, $2, t, $4 FROM unnest($3::text[]) AS t "
        "ON CONFLICT DO NOTHING",
        owner_id, group_key, sorted(uniq), op_id,
    )


async def _premark_invite_targets(pool, owner_id: int, group_key: str, op_id: int,
                                  targets) -> bool:
    """Пометить цели ДО отправки: обрыв внутри пачки звал их второй раз.

    Запись по ходу прогона (`_record_invited_targets` пачка за пачкой) закрыла
    потерю ВСЕГО дедупа, но не окно внутри пачки. Движок зовёт цели по одной с
    паузами 2–4с против банов — пятёрка идёт 10–20 секунд, по номерам дольше, и
    до возврата пачки в журнале нет никого. SIGTERM на деплое приходит в это
    окно штатно (пуш в рабочую ветку уезжает в прод), и следующий прогон звал
    уже приглашённых второй раз — на самой баноопасной операции продукта.

    Поэтому пачка метится ПЕРЕД сетью, а с тех, кого Telegram не рассматривал
    (флуд, таймаут, приватность, «номер не в Telegram»), метка снимается по
    ответу — `_unmark_untried_invites`. Цена обрыва теперь в другую сторону: до
    batch_size целей могут остаться помеченными, не получив приглашения. Для
    инвайта это дешевле повторного приглашения — тот же выбор, что и у
    остальных необратимых действий: метить ДО, а не после.

    Метится только главный ключ группы; алиасы кампании пишутся по факту.

    Сбой записи операцию не роняет: это возврат к прежнему поведению (пачку всё
    равно запишет подтверждение после ответа), а не потеря людей. False —
    запись не подтверждена.
    """
    _keys = {str(t) for t in targets if t is not None}
    if not _keys:
        return True
    for _attempt in (1, 2):
        try:
            await _invite_log_insert(pool, owner_id, group_key, op_id, _keys)
            return True
        except asyncio.CancelledError:
            _note_protective_write_cancelled(
                "invite_dedup_batch", f"[op={op_id}]",
                "предзапись пачки инвайта потеряна, следующий прогон может "
                "позвать тех же людей второй раз")
            raise
        except Exception:
            if _attempt == 1:
                await asyncio.sleep(0.5)
                continue
            log.error(
                "invite dedup: ПРЕДЗАПИСЬ ПАЧКИ НЕ УДАЛАСЬ op=%s owner=%s целей=%d — "
                "обрыв внутри этой пачки снова может позвать их второй раз",
                op_id, owner_id, len(_keys))
            _reliability_metric(
                "infragram_invite_dedup_write_failures_total", op_type="mass_invite")
            return False
    return False


async def _unmark_untried_invites(pool, owner_id: int, group_key: str, op_id: int,
                                  batch, settled, *, keep=()) -> bool:
    """Снять предзапись с тех, кого Telegram не рассматривал.

    Иначе человек, на котором один раз моргнула сеть или пришёл флуд, был бы
    помечен приглашённым и не позвался больше НИКОГДА (жалоба владельца —
    ровно поэтому временные сбои в дедуп не писались и раньше).

    Решённые цели (добавлен / уже в чате / мёртвый username) приходят поимённо
    в `settled`, остальное из пачки — не рассмотрено. `keep` — цели, запись
    которых этот прогон уже подтвердил: их метка не снимается.

    Снимаем ТОЛЬКО свои метки (`op_id`): строку, которую записала другая
    операция или прошлый прогон, удалять нельзя — это и было бы вторым
    приглашением. `ON CONFLICT DO NOTHING` предзаписи чужую строку не
    переписывает, поэтому её op_id остаётся чужим и под условие она не
    попадает.

    Сбой снятия стоит целей: они останутся помеченными. Громко и счётчиком.
    """
    from services.contact_opt_out import compare_key as _ck

    _done = {_ck(str(x)) for x in (settled or []) if x is not None}
    _drop = sorted({str(b) for b in batch if b is not None
                    and _ck(str(b)) not in _done} - set(keep or ()))
    if not _drop:
        return True
    for _attempt in (1, 2):
        try:
            await pool.execute(
                "DELETE FROM invite_target_log WHERE owner_id=$1 AND group_key=$2 "
                "AND target = ANY($3::text[]) AND op_id = $4",
                owner_id, group_key, _drop, op_id)
            return True
        except asyncio.CancelledError:
            _note_protective_write_cancelled(
                "invite_unmark", f"[op={op_id}]",
                "снятие предзаписи потеряно, цели числятся приглашёнными и "
                "больше не позовутся")
            raise
        except Exception:
            if _attempt == 1:
                await asyncio.sleep(0.5)
                continue
            log.error(
                "invite dedup: СНЯТИЕ ПРЕДЗАПИСИ НЕ УДАЛОСЬ op=%s owner=%s целей=%d — "
                "их Telegram не рассматривал, но помеченными они больше не позовутся",
                op_id, owner_id, len(_drop))
            _reliability_metric(
                "infragram_invite_unmark_failures_total", op_type="mass_invite")
            return False
    return False


async def _fleet_ids_with_session(pool: asyncpg.Pool, owner_id: int) -> list[int]:
    """id активных аккаунтов владельца, у которых есть сессия.

    Только выборка id: сессий здесь никто не открывает, поэтому захват не нужен.
    Вынесено из `_exec_contacts_import`: тот лишь ставит отдельную операцию
    contacts_push, а аккаунты захватывает уже её исполнитель
    (`_exec_contacts_push` → try_claim_account). Храповики захвата
    (test_executors_claim_sessions, test_one_session_is_never_used_by_two_operations)
    считают «открывает сессию» по упоминанию session_str в теле исполнителя.
    """
    rows = await _safe_fetch(pool,
        "SELECT id FROM tg_accounts WHERE owner_id=$1 "
        "AND session_str IS NOT NULL AND session_str <> '' AND is_active "
        "ORDER BY id", owner_id) or []
    return [int(r["id"]) for r in rows]


async def _exec_contacts_import(
    pool: asyncpg.Pool, op_id: int, owner_id: int, params: dict
) -> dict:
    """Импорт базы контактов из файла в хранилище — в ФОНЕ.

    Раньше разбор и запись шли инлайн в HTTP-запросе: большая база (тысячи
    строк) не укладывалась в таймаут шлюза, запрос обрывался, и в хранилище не
    попадало ничего. Теперь веб только сохраняет файл во временный, а разбор и
    запись (с дедупом по телефону) делает воркер без таймаута. По успеху —
    авто-выгрузка в книги всего флота (тот же contacts_push), чтобы владельцу
    хватило одного действия: «загрузить базу» → и хранилище, и книги флота.

    Повтор безопасен: дедуп по телефону сливает, а не задваивает.
    """
    import os as _os
    from services.contacts_hub import file_import as _fi

    path = str(params.get("path") or "")
    filename = str(params.get("filename") or "contacts")
    if not path or not _os.path.exists(path):
        return {"status": "failed",
                "summary": "⚠️ Файл базы не найден (устарел или уже обработан)."}
    try:
        with open(path, "rb") as f:
            data = f.read()
    except Exception as exc:
        return {"status": "failed",
                "summary": f"⚠️ Не удалось прочитать файл базы: {str(exc)[:80]}"}
    finally:
        # Временный файл больше не нужен ни при успехе, ни при сбое чтения.
        try:
            _os.unlink(path)
        except Exception:
            pass
    try:
        # Разбор файла — чистый CPU: xlsx на 50 тыс. строк это ~3 с, и на
        # цикле событий они останавливали бы весь процесс — бот, мини-апп и
        # остальные операции. Поэтому в поток.
        rows = await asyncio.to_thread(_fi.parse_contacts, filename, data)
    except Exception as exc:
        from services.document_reader import Unsupported
        if isinstance(exc, Unsupported):
            return {"status": "failed", "summary": f"⚠️ Файл не прочитан: {exc}."}
        log.exception("contacts_import op=%d parse owner=%s", op_id, owner_id)
        return {"status": "failed",
                "summary": "⚠️ Не удалось разобрать файл. Поддерживаются Excel "
                           "(.xlsx, все листы), CSV, OpenOffice (.ods), vCard, Word, "
                           "PDF, HTML, JSON, SQLite, текст и архив .zip с ними."}
    if not rows:
        return {"status": "done", "ok": 0, "failed": 0,
                "summary": "📥 В файле не нашлось ни телефонов, ни имён — "
                           "в хранилище ничего не добавлено."}
    try:
        summary = await _fi.import_contacts(pool, owner_id, rows, source="импорт")
    except Exception:
        log.exception("contacts_import op=%d import owner=%s", op_id, owner_id)
        return {"status": "failed", "summary": "⚠️ Ошибка записи контактов в хранилище."}
    added = int(summary.get("created", 0)) + int(summary.get("updated", 0))
    tail = ""
    # По успеху — авто-выгрузка в книги всего флота (одно действие владельца).
    if added:
        try:
            _acc_ids = await _fleet_ids_with_session(pool, owner_id)
            if _acc_ids:
                from services import operation_bus
                _pid = await operation_bus.submit(
                    pool, owner_id, "contacts_push", {"account_ids": _acc_ids},
                    total_items=len(_acc_ids),
                    label=f"Контакты → книги флота: {len(_acc_ids)} акк.",
                    bypass_plan_check=True)
                tail = (f"\n📲 Запущена выгрузка в книги флота "
                        f"({len(_acc_ids)} акк., операция #{_pid}).")
        except Exception:
            log.warning("contacts_import op=%d: авто-push не поставлен owner=%s",
                        op_id, owner_id, exc_info=True)
            tail = "\n⚠️ Контакты в хранилище, но выгрузку в книги флота запустите кнопкой «📲 В книги флота»."
    return {
        "status": "done",
        "ok": added,
        "failed": int(summary.get("skipped", 0)),
        "summary": (f"📥 База загружена в хранилище: разобрано "
                    f"{summary.get('total', 0)}, новых {summary.get('created', 0)}, "
                    f"обновлено {summary.get('updated', 0)}"
                    + (f", пропущено {summary['skipped']}" if summary.get('skipped') else "")
                    + tail)}


async def _exec_contacts_push(
    pool: asyncpg.Pool, op_id: int, owner_id: int, params: dict
) -> dict:
    """Синхронизация с устройства: хранилище контактов → книга аккаунта.

    Повтор безопасен: аккаунт сначала читает свою книгу и шлёт только
    недостающих (services/contacts_hub/device_sync). После выгрузки книга
    читается обратно в хранилище, чтобы оно знало, у кого какие контакты.
    """
    from database import db as _db
    from services.contacts_hub import device_sync
    from services.contacts_hub.sync_service import sync_account

    acc_ids = [int(i) for i in (params.get("account_ids") or [])]
    contacts = await device_sync.hub_contacts(pool, owner_id)
    if not contacts:
        return {"status": "done", "ok": 0, "failed": 0,
                "summary": "📲 В хранилище нет контактов с номером — выгружать нечего."}
    lines: list[str] = []
    total_sent = total_imp = total_left = 0
    failed = 0
    for acc_id in acc_ids:
        # «Остановить» здесь не слышали вовсе: выгрузка идёт по аккаунтам, у
        # каждого push_contacts плюс обратное чтение книги (до 600с), и на
        # флоте это часы. Владелец останавливал операцию, а она продолжала
        # заливать контакты аккаунт за аккаунтом; узнавал он об этом по тому,
        # что книга менялась после стопа.
        if await _is_cancelled(pool, op_id):
            summary = (f"⏹ Остановлено: добавлено {total_imp} из {total_sent} "
                       f"отправленных\n" + "\n".join(lines[:20]))
            return {"status": "cancelled", "ok": total_imp, "failed": failed,
                    "summary": summary}
        acc = await _db.get_account_for_telethon(pool, acc_id, owner_id)
        label = (acc or {}).get("phone") or f"#{acc_id}"
        if not acc or not acc.get("session_str"):
            failed += 1
            lines.append(f"• {label}: сессия недоступна")
            continue
        if await _infra_mem.is_account_quarantined(pool, acc_id):
            lines.append(f"• {label}: аккаунт в карантине — синхронизация отложена")
            continue
        if not await try_claim_account(acc_id):
            return {"status": "requeue",
                    "summary": "⏳ Аккаунт занят другой операцией — синхронизация позже"}
        try:
            r = await device_sync.push_contacts(acc["session_str"], dict(acc), contacts)
        finally:
            await release_accounts([acc_id])
        if r.get("flood_wait"):
            try:
                from services.flood_engine import record_flood
                await record_flood(pool, acc_id, int(r["flood_wait"]), "contacts", op_id)
            except Exception:
                log_exc_swallow(log, f"contacts_push: пауза не записана acc={acc_id}")
        if r.get("error"):
            failed += 1
            lines.append(f"• {label}: не удалось — {r['error'][:80]}")
            continue
        total_sent += r["sent"]
        total_imp += r["imported"]
        total_left += r["left"]
        lines.append(
            f"• {label}: добавлено {r['imported']} (отправлено {r['sent']}, "
            f"уже было {r['already']})"
            + (f", не дошла очередь {r['left']}" if r["left"] else "")
            + (" — Telegram попросил паузу" if r.get("flood_wait") else ""))
        try:
            await asyncio.wait_for(sync_account(pool, owner_id, acc_id), timeout=600)
        except Exception:
            log_exc_swallow(log, f"contacts_push: обратное чтение книги acc={acc_id}")
    await _safe_execute(
        pool, "UPDATE operation_queue SET done_items=total_items WHERE id=$1", op_id)
    summary = (f"📲 Синхронизация контактов с устройства: добавлено {total_imp} "
               f"из {total_sent} отправленных\n" + "\n".join(lines[:20]))
    if total_left:
        summary += (f"\n⏸ Не дошла очередь: {total_left} — доедут при следующей "
                    "синхронизации")
    return {"status": "done" if not failed or failed < len(acc_ids) else "failed",
            "ok": total_imp, "failed": failed, "summary": summary}


async def _exec_contacts_sync(
    pool: asyncpg.Pool, op_id: int, owner_id: int, params: dict
) -> dict:
    """Фоновая синхронизация контактов флота в единый хаб.

    Инлайн в HTTP-запросе 20+ аккаунтов не укладывались в таймаут шлюза и
    обрывались (клиент отключался → gather отменялся → в БД попадала лишь часть
    или НИЧЕГО). В фоне op_worker таймаута нет: sync_all_accounts проходит весь
    флот с внутренней конкуренцией и пишет контакты по мере обработки. Именно так
    «28 аккаунтов с контактами» перестают показывать пустой хаб.
    """
    from services.contacts_hub.sync_service import sync_all_accounts

    # Ограничение по времени: зависший на сети аккаунт не должен держать
    # единственный слот воркера бесконечно (уже записанные контакты сохранятся —
    # sync_account коммитит по контакту). 20 минут — с запасом на первичный полный
    # сбор большого флота (тысячи диалогов на аккаунт).
    try:
        res = await asyncio.wait_for(sync_all_accounts(pool, owner_id), timeout=1200)
    except asyncio.TimeoutError:
        # 'partial', а не 'done'. Работа была, но не доведена — ровно для этого
        # случая существует отдельный терминальный статус (см. его разбор выше).
        # С 'done' синхронизация стояла в списке операций как успешная, и о
        # срыве владелец узнавал только если открывал текст итога; всё, что
        # считает неудачи по статусу (сводки, здоровье, разбор «что не доехало»),
        # срыва не видело вовсе. Прогресс тоже больше не дописывается до конца:
        # до конца он не дошёл, а N из N — это обещание, которого не было.
        log.warning(
            "contacts_sync op=%d owner=%s: прервана по таймауту (20 мин) — "
            "часть контактов сохранена, операция закрывается как неполная",
            op_id, owner_id)
        _reliability_metric("infragram_op_timeouts_total", op_type="contacts_sync")
        return {"status": "partial", "ok": 0, "failed": 0,
                "summary": "⏳ Синхронизация прервана по таймауту (20 мин) — часть "
                           "контактов сохранена. Запустите ещё раз, чтобы дособрать."}
    synced = int(res.get("total_synced", 0) or 0)
    created = int(res.get("total_created", 0) or 0)
    found = int(res.get("accounts_found", 0) or 0)
    errs = res.get("errors") or []
    await _safe_execute(
        pool, "UPDATE operation_queue SET total_items=$1, done_items=$1 WHERE id=$2",
        max(found, 1), op_id)
    if synced:
        summary = (f"✅ Синхронизировано контактов: {synced} (новых {created}) "
                   f"с {found} аккаунтов")
    else:
        # Честная причина из sync_all_accounts (различает системный сбой транспорта
        # и изолированные проблемы), а не гадание «устаревшие сессии».
        summary = "⚠️ " + (res.get("message") or f"Контакты не получены с {found} аккаунтов")
    return {"status": "done", "ok": synced, "failed": len(errs), "summary": summary}


# Явно небезопасные статусы аккаунта: инвайт с них = мгновенный бан или холостой
# ход. НЕ включаем 'active'/'cooldown'/'warming' и т.п. — свежие рабочие аккаунты
# отсевом НЕ трогаем (их бережёт cold-start дневного бюджета, а не блок).
# Набор — из общего словаря эффективных статусов: свой список пропускал
# `deleted` и `frozen`, то есть инвайт — самый баноопасный путь продукта — брал
# в работу аккаунт, который все остальные двери уже не берут.
_INVITE_UNSAFE_STATUS = _acc_status.EFFECTIVE_DEAD_STATUSES


async def _filter_unready_for_invite(pool, op_id: int, accounts: list) -> list:
    """Отсеять аккаунты в ЯВНО небезопасном статусе. Fail-open.

    Раньше здесь стоял порог по trust (readiness>=0.50), но свежие аккаунты имеют
    trust_score=NULL→0.0 и отсекались даже с прокси (35+0+10=45<50) — для смешанного
    флота это вырезало свежее большинство и «флот не стартовал». Свежие аккаунты —
    ядро продукта; их безопасность держит cold-start бюджета, а не этот отсев.
    Здесь режем ТОЛЬКО заведомо мёртвые/забаненные/спамблок-аккаунты (по acc_status).
    _ACC_COLS не тянет acc_status → берём одним запросом. Пусто останется → fail-open."""
    if not accounts:
        return accounts
    ids = [int(a["id"]) for a in accounts]
    try:
        rows = await pool.fetch(
            "SELECT id, acc_status FROM tg_accounts WHERE id = ANY($1::bigint[])", ids)
    except Exception:
        return accounts  # нет сигналов → не режем
    meta = {int(r["id"]): (r["acc_status"] or "") for r in rows}
    kept = [a for a in accounts
            if str(meta.get(int(a["id"]), "")).strip().lower() not in _INVITE_UNSAFE_STATUS]
    if kept and len(kept) != len(accounts):
        log.info("mass_invite op=%d: %d аккаунтов в небезопасном статусе "
                 "(spamblock/banned/…) — пропущены", op_id, len(accounts) - len(kept))
        return kept
    return accounts  # все небезопасны → fail-open (не обнуляем операцию)


async def _exec_create_chatlist_folder(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Собрать общую папку из своих чатов и экспортировать chatlist-ссылку.

    Инвайтинг «от обратного»: одна ссылка добавляет человеку сразу всю связку
    каналов+чат. Ссылку экспортирует сессия аккаунта-владельца — поэтому это
    операция, а не синхронный вызов из API (баноопасность/FloodWait/Premium-гейт
    решаются здесь, в защищённом слое).
    """
    from services import account_manager, chatlist_folders as cf
    from database import db as _db

    folder_id = params.get("folder_id")
    title = params.get("title") or "Подборка"
    chat_ids = [int(c) for c in (params.get("chat_ids") or [])]
    acc_id = params.get("acc_id")
    if not chat_ids:
        return {"status": "failed", "summary": "⚠️ В папке нет чатов"}

    # Идемпотентность повтора. Повтор здесь штатный: `_maybe_requeue` после
    # сетевой ошибки, сброс зависшей операции сторожем, перезапуск контейнера
    # (рабочая ветка едет на Railway, перезапуск — на каждом деплое). Исполнитель
    # пошёл бы сначала и СОЗДАЛ В TELEGRAM ВТОРУЮ ПАПКУ с тем же названием и
    # вторую chatlist-ссылку. Первая при этом осиротела бы: в базе хранится одна
    # ссылка на папку, и запись её затирает — отозвать потерянную владелец уже
    # не может, а папок у аккаунта конечное число.
    #
    # Журналом служит сама строка папки, как у кросспостинга — курсор связки.
    # Схема это и предполагала: комментарий к `filter_id` в
    # schema_v199_chatlist_folders.sql говорит «нужен для повторного экспорта той
    # же папки, а не создания новой при каждом клике», и `existing_filter_id` у
    # `create_shared_folder_link` для этого есть — просто никто его не передавал.
    _existing_filter_id = None
    if folder_id:
        _prev = await _safe_fetchrow(
            pool,
            "SELECT status, invite_link, filter_id FROM chatlist_folders "
            " WHERE id=$1 AND owner_id=$2",
            int(folder_id), owner_id,
            log_ctx=f"[chatlist_folder_resume op={op_id}]")
        if _prev and _prev["status"] == "ready" and _prev["invite_link"]:
            log.info("chatlist folder op=%d: ссылка уже выдана прошлым прогоном "
                     "(folder=%s) — Telegram не трогаем", op_id, folder_id)
            return {"status": "done", "invite_link": _prev["invite_link"],
                    "summary": f"📁 Папка готова — ссылка: {_prev['invite_link']}"}
        if _prev and _prev["filter_id"]:
            # Папка в Telegram уже создана, сорвался только экспорт ссылки.
            # Переиспользуем её, иначе рядом встанет вторая такая же.
            _existing_filter_id = int(_prev["filter_id"])
            log.info("chatlist folder op=%d: папка %s уже создана в Telegram "
                     "(filter_id=%s) — переиспользуем", op_id, folder_id,
                     _existing_filter_id)

    # Аккаунт-владелец сессии: либо указанный (загрузка одного по id), либо —
    # через единую флуд-осознанную дверь (resource_selector), а НЕ сырым SELECT
    # мимо неё: иначе можно взять аккаунт в кулдауне/на мёртвом прокси.
    if acc_id:
        acc = await _safe_fetchrow(pool,
            "SELECT id, session_str, first_name, phone, username, device_model, "
            "system_version, app_version, lang_code, system_lang_code, cf_relay_url, "
            "proxy_id FROM tg_accounts WHERE id=$1 AND owner_id=$2 "
            "AND is_active=TRUE AND session_str IS NOT NULL", int(acc_id), owner_id)
        if acc:
            # Тот же сырой SELECT, о котором предупреждает комментарий выше:
            # фильтры единой двери (пауза Telegram, мёртвый статус) к явно
            # указанному аккаунту применяются отдельной проверкой.
            _parked = await _single_account_parked(pool, int(acc["id"]))
            if _parked:
                return _parked
    else:
        from services import resource_selector as _rs

        _cands = await _rs.select_all_active(pool, owner_id, action_type="default")
        acc = _cands[0] if _cands else None
    if not acc:
        return {"status": "failed", "summary": "⚠️ Нет активного аккаунта с сессией"}

    claimed = await try_claim_accounts([int(acc["id"])])
    if not claimed:
        return {"status": "requeue", "summary": "⚠️ Аккаунт занят другой операцией"}
    try:
        res = await account_manager.create_shared_folder_link(
            acc["session_str"], cf.clean_title(title), chat_ids, _acc=dict(acc),
            existing_filter_id=_existing_filter_id)
    finally:
        await release_accounts([int(acc["id"])])

    if folder_id:
        try:
            await _db.set_chatlist_folder_result(pool, int(folder_id), owner_id, res)
        except Exception:
            log.warning("chatlist folder: не удалось записать итог folder=%s", folder_id)

    if not res.get("ok"):
        kind = res.get("error_kind")
        if kind == "premium":
            msg = ("⚠️ Для общих папок Telegram требует Premium на аккаунте, "
                   "которым создаётся папка. Включите Premium или выберите другой аккаунт.")
        elif kind == "peer":
            msg = "⚠️ Аккаунт не админ ни в одном из выбранных чатов — папку не собрать."
        elif kind == "flood":
            # Пауза принадлежит аккаунту и переживает эту операцию: без записи
            # следующая взяла бы его первым как свободного.
            await _note_flood_penalty(
                pool, int(acc["id"]), res.get("flood_wait") or 0,
                "shared_folder", op_id)
            msg = f"⚠️ Telegram просит подождать: {res.get('error')}"
        elif kind == "auth":
            msg = "⚠️ Сессия аккаунта недействительна — переимпортируйте его."
        else:
            msg = f"⚠️ Не удалось создать папку: {res.get('error')}"
        return {"status": "failed", "summary": msg}

    return {"status": "done", "invite_link": res.get("invite_link"),
            "summary": f"📁 Папка готова — ссылка: {res.get('invite_link')}"}


def _select_reconcile_admin_targets(
    admins: list[dict], promoter_uid, fleet_uids: set
) -> list[int]:
    """Ядро сверки админов: из РЕАЛЬНОГО списка админов канала выбрать tg_user_id
    НАШИХ инвайтеров флота, которых надо снять. Чистая функция — ни сети, ни БД,
    поэтому тестируется изолированно (ошибка здесь = разжалование чужого админа
    или создателя канала, это дороже обычного бага).

    Возвращаем user_id, удовлетворяющий ОДНОВРЕМЕННО ВСЕМ условиям:
      • есть в флоте владельца (fleet_uids — его tg_accounts.tg_user_id);
      • НЕ создатель канала (is_creator) и НЕ сам промоутер (promoter_uid);
      • носит подпись нашего промоута инвайтера: invite_users=True И при этом
        НЕ может менять инфо (change_info) и НЕ может постить (post_messages).
    Последнее отсекает со-админов, которых владелец назначил вручную с полными
    правами, — их не трогаем. Создателя и чужих (не из флота) админов не
    возвращаем никогда."""
    pid = int(promoter_uid) if promoter_uid else 0
    out: list[int] = []
    for ad in admins or []:
        if ad.get("is_creator"):
            continue
        uid = int(ad.get("user_id") or 0)
        if not uid or uid == pid or uid not in fleet_uids:
            continue
        r = ad.get("rights") or {}
        if not r.get("invite_users"):
            continue
        if r.get("change_info") or r.get("post_messages"):
            continue
        out.append(uid)
    return out


# Потолок на ОДИН вызов promote_to_admin_ex из инвайта. Внутри вызова идут
# подключение промоутера (до 30с), резолв инвайтера, при промахе — прогрев кэша
# участниками канала (до 60с) и сам EditAdmin (до 45с, с откатом анонимности —
# ещё один). Прежние 45с снаружи обрывали выдачу на прогреве в любом крупном
# канале: TimeoutError шёл как «error», три таких — и инвайтер выводился из
# круга «без прав», хотя права ему выдавались штатно.
_PROMOTE_CALL_TIMEOUT_S = 150

# Окончательные отказы промоутера (promote_to_admin_ex): у следующего инвайтера
# будет ровно тот же ответ.
_PROMOTER_FINAL_REFUSALS = frozenset({"no_add_admins", "rights_forbidden"})


async def _exec_mass_invite(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Массовое добавление пользователей в группу.

    Распределяет user_refs и phones между аккаунтами равномерно.
    При PeerFlood у аккаунта — переключается на следующий.
    """
    from collections import deque

    from services import daughter_groups
    from services import showcase_layer
    from services import mass_inviter_engine as inv

    group = params.get("group", "")
    source = params.get("source", "")
    account_ids = [int(i) for i in (params.get("account_ids") or [])]
    user_refs: list[str | int] = list(params.get("user_refs") or [])
    phones: list[str] = list(params.get("phones") or [])
    batch_size: int = int(params.get("batch_size") or 5)
    # Размер батча задал владелец (поле на экране инвайта), а не подставили
    # умолчание. Такой батч «авто» не уменьшает: см. ветку `_pace == "auto"`.
    _batch_explicit = bool(params.get("batch_size_explicit"))
    # Темп: множитель паузы между батчами (инвайт — самая баноопасная операция).
    _pace = params.get("pace") or "normal"
    _pace_mult = {"slow": 2.5, "normal": 1.0, "fast": 0.5}.get(_pace, 1.0)
    _auto_reason = ""
    _batch_delay = 3.0 * _pace_mult
    # Максимум инвайтов за прогон (0 = без лимита) и лимит на аккаунт за прогон.
    try:
        _max_invites = max(0, int(params.get("max_invites") or 0))
    except (TypeError, ValueError):
        _max_invites = 0
    try:
        _per_acc_limit = max(0, int(params.get("per_account_limit") or 0))
    except (TypeError, ValueError):
        _per_acc_limit = 0
    # Режим «один проход»: осознанный выбор пользователя закрыть аудиторию за один
    # прогон, НЕ полагаясь на консервативный ПРЕДСКАЗАННЫЙ суточный лимит. Мы не
    # снимаем защиту целиком — потолок остаётся _INVITE_LIMIT_CEILING (за ним бан
    # почти гарантирован), а реальными тормозами становятся живые сигналы Telegram
    # (FloodWait/PeerFlood → аккаунт в cooldown) и стоп-кран флота (flood_storm).
    # Т.е. меняем ГАДАНИЕ о безопасном числе на реакцию по ФАКТУ, как у конкурентов.
    _one_pass = bool(params.get("one_pass"))
    # Режим объёма на аккаунт: "auto" (по истории) | "fixed" (one_pass+лимит) |
    # "progressive" (по возрасту/доверию аккаунта). Влияет на _acc_budget ниже.
    _volume_mode = str(params.get("volume_mode") or "").strip().lower()
    # Метод инвайта:
    #   "direct" — обычный InviteToChannelRequest (нужны права add_users);
    #   "admin"  — трюк через админку: цель промоутится в админы (это добавляет её
    #              в чат) → сразу снимаются все права → цель остаётся участником.
    #              Обходит приватность «кто может добавлять» и не требует, чтобы
    #              инвайтер имел право add_users — только право промоута (add_admins).
    #   "link"   — мягкий инвайт: рассылка ссылки-приглашения в ЛС; человек сам
    #              вступает. Полностью обходит приватность, наименее опасен, но не
    #              гарантирует вступление (ok = ссылка доставлена).
    _invite_method = str(params.get("invite_method") or "direct").strip().lower()
    if _invite_method not in ("direct", "admin", "link"):
        _invite_method = "direct"
    # Безопасный режим (governor уровня ЧАТА): дросселирует частоту системных
    # событий/мин по чату, замораживает приём при chat-flood, стопит на «мёртвом»
    # чате и серии выходов/жалоб. См. services/smart_invite.py.
    _safe_mode = str(params.get("safe_mode") or "").strip().lower() in ("1", "true", "yes", "on")
    # Пакетное добавление одним запросом (opt-in). Пер-операционный флаг поверх
    # глобального INVITE_BULK_API: обкатывать такое нужно на ЧАСТИ флота, а не
    # переключать сразу всем. None = взять значение из окружения.
    _bulk_api = params.get("bulk_api")
    _bulk_api = None if _bulk_api is None else bool(_bulk_api)
    # Канарейка пакетного пути (services/mass_rollout): выключатель сильнее
    # явного флага, дальше — явный флаг, глобальный рубильник, список владельцев
    # и доля операций. Решение одно на операцию — путь не скачет между батчами.
    from services import mass_rollout as _rollout
    _bulk_api, _bulk_reason = await _rollout.bulk_invite_decision(
        pool, op_id, owner_id, _bulk_api)
    # Необязательный текст сообщения для метода «ссылка в ЛС» ({link} — плейсхолдер) —
    # используется и самим методом «link», и финальным фолбэком ниже.
    _link_msg = params.get("link_message") or None
    # Финальный фолбэк: кого не взял НИ ОДИН способ (прямой инвайт отклонён
    # приватностью, промоут-трюк тоже не смог) — вместо того чтобы просто
    # списать цель в «ошибки», отправляем ей ссылку-приглашение в ЛС. Явный
    # запрос владельца: «тех кого не удаётся заинвайтить никаким способом
    # нужно приглашать через сообщение со ссылкой». По умолчанию включён
    # (как и promote_trick) — это НАИМЕНЕЕ баноопасный из всех методов
    # (см. docstring invite_via_link_batch), не добавляет риска сверх того,
    # что уже даёт основной метод. Неприменим, если весь прогон и так идёт
    # методом «link» — фолбэку тогда падать некуда, все уже получают ссылку.
    _link_fallback = params.get("link_fallback", True) and _invite_method != "link"
    # «Мать-Дочка»: приглашать не в боевую (мать) группу, а в одноразовую дочернюю
    # с закреплённым редиректом на мать — риск бана инвайта поглощает расходник.
    # Если Telegram закрывает дочернюю группу, op_worker подставляет следующую и
    # продолжает прогон вместо полной остановки кампании (см. _rotate_daughter).
    _use_daughter = bool(params.get("use_daughter_groups"))
    # Витрина — буфер МЕЖДУ дочерней группой и боевым каналом. Без неё дочерняя
    # ведёт прямо в мать, и та получает всплеск вступлений по одной ссылке —
    # вектор, от которого «Мать-Дочка» не защищает. Осмысленна только вместе с
    # дочерними группами: сама по себе она лишь добавляет звено.
    _use_showcase = bool(params.get("use_showcase")) and _use_daughter
    # Переливание по резерву каналов: канал упёрся в лимит приглашённых или
    # словил флуд — берём следующий пустой канал из резерва, оформляем его так
    # же (channel_setup) и приглашаем туда оставшихся. С «Мать-Дочкой» не
    # совмещается: у неё своя ротация расходных групп.
    from services import invite_overflow as _ovf
    _reserve_ids = _ovf.clean_reserve_ids(params.get("reserve_channels"))
    _ch_setup = _ovf.clean_setup(params.get("channel_setup"))
    _setup_main = bool((params.get("channel_setup") or {}).get("apply_main", True)) \
        if isinstance(params.get("channel_setup"), dict) else False
    try:
        _per_channel_limit = max(0, int(params.get("per_channel_limit") or 0))
    except (TypeError, ValueError):
        _per_channel_limit = 0
    _use_overflow = bool(_reserve_ids) and not _use_daughter

    if not group:
        return {"status": "failed", "summary": "⚠️ Не указана группа для инвайта"}

    # Последний рубеж: операция могла прийти не только из мини-аппа (бот, цепочка
    # продолжения, внешний API). Отказ ДО клейма аккаунтов и подключения — иначе
    # негодная ссылка сжигает прогон и суточные лимиты флота.
    _gok, _gwhy = inv.validate_group_ref(group, strict=False)
    if not _gok:
        return {"status": "failed",
                "summary": f"⚠️ {_gwhy}\n   Получено: {str(group)[:80]}"}

    if _pace == "auto":
        # Режим «авто»: темп берётся не из трёх чисел, выбранных вслепую, а из
        # состояния ВСЕГО флота за сегодня. Telegram смотрит на аккаунты как на
        # группу, поэтому и решение общее: флуд у одного тормозит всех.
        try:
            from services.flood_engine import auto_strategy
            _st = await auto_strategy(pool, owner_id)
            _pace_mult = float(_st.get("pace_mult") or 1.0)
            _batch_delay = 3.0 * _pace_mult
            _auto_reason = str(_st.get("reason") or "")
            if _st.get("batch_size"):
                if not _batch_explicit:
                    batch_size = min(batch_size, int(_st["batch_size"]))
                elif int(_st["batch_size"]) < batch_size:
                    # Владелец сам задал размер батча — он и действует. Раньше
                    # «авто» молча резало его до 1 после трёх флудов по флоту
                    # за день (то есть почти каждый день у большого флота), и
                    # аккаунт приглашал по одному при батче 10 на экране.
                    # Темп «авто» по-прежнему тормозит паузами, а живые флуды
                    # по-прежнему уводят аккаунт в паузу.
                    log.info("mass_invite op=%d: авто предлагает батч %s, оставлен "
                             "заданный владельцем %d", op_id, _st["batch_size"],
                             batch_size)
                    _auto_reason += f"; размер батча — ваш ({batch_size})"
            log.info("mass_invite op=%d: авто-стратегия ×%.2f, батч %d (%s)",
                     op_id, _pace_mult, batch_size, _auto_reason)
        except Exception:
            # «Авто» не имеет права быть опаснее обычного режима: сбой расчёта →
            # базовый темп, а не самый быстрый.
            log.debug("mass_invite: auto strategy unavailable op=%d", op_id)
            _pace_mult, _batch_delay = 1.0, 3.0

    # ── Аудитория ────────────────────────────────────────────────────────────
    # Список либо передан явно (бот-хендлер шлёт user_refs/phones), либо задан
    # источником (мини-апп шлёт только {group, source}) — тогда грузим его здесь.
    #
    # ПОРЯДОК ВАЖЕН. Раньше источник читался одним `LIMIT 2000`, и только потом
    # применялись дедуп и реестр «не приглашать». Для второй кампании в ту же
    # группу это давало ложный тупик: свежие 2000 целиком состояли из уже
    # приглашённых, операция завершалась словами «все цели уже приглашались,
    # соберите свежую аудиторию» — при том, что в базе лежали десятки тысяч
    # НЕтронутых. Пользователь шёл собирать аудиторию, которая у него уже была.
    #
    # Теперь фильтры известны ДО чтения, а источник читается страницами, пока не
    # наберётся нужное число СВЕЖИХ целей (или источник не кончится). Усечение
    # больше не молчаливое: сколько отброшено и осталось — видно в итоге.
    _group_key = inv.parse_group_ref(group)
    _skip_invited = bool(params.get("skip_invited", True))
    _already = await _load_invited_targets(pool, owner_id, _group_key) if _skip_invited else set()
    from services import contact_opt_out as _coo
    # strict: в инвайте реестр — тоже обещание человеку, и пустой набор на
    # сбое позвал бы тех, кто просил его не звать.
    _oo = await _coo.load_opted_out(pool, owner_id, strict=True)
    _oo_keys = {_coo.compare_key(t) for t in _oo}
    _deduped = 0
    _opted_out = 0
    _dup_in_list = 0              # повторы внутри самого списка аудитории
    _seen_keys: set = set()
    _source_exhausted = True     # источник вычитан до конца (не упёрлись в потолок)

    def _fresh(ref) -> bool:
        """Цель не приглашалась в эту группу и не в реестре «не приглашать».

        Сравнение регистронезависимо для username'ов: '@Ivan' и '@ivan' —
        один и тот же человек, и Telegram матчит их именно так. Раньше дедуп
        сравнивал строки как есть, поэтому один и тот же человек, попавший в
        аудиторию из двух парсингов с разным регистром, получал два инвайта в
        одну группу (opt-out это уже учитывал, дедуп — нет).
        """
        nonlocal _deduped, _opted_out, _dup_in_list
        key = _coo.compare_key(str(ref))
        if key in _oo_keys:
            _opted_out += 1
            return False
        if _skip_invited and key in _already:
            _deduped += 1
            return False
        # Один человек дважды в самом списке: спаршен из двух каналов, вставлен
        # дважды, '@Ivan' и '@ivan'. Раньше такой получал два приглашения за
        # один прогон — дедуп сверял только с прошлыми прогонами.
        if key in _seen_keys:
            _dup_in_list += 1
            return False
        _seen_keys.add(key)
        return True

    if not user_refs and not phones:
        # Потолок пула целей за операцию. Прежние 2000 были и потолком, и
        # причиной ложного тупика выше; остаток всё равно уезжает в продолжение
        # (_schedule_invite_continuation), поэтому больший пул только помогает —
        # цепочка наконец получает, что дотягивать.
        _AUD_CAP = _INVITE_AUDIENCE_CAP
        _PAGE = 2000

        async def _page_source(sql: str, *args) -> list:
            """Читать источник страницами, оставляя только свежие цели.

            Возвращает список пар (ref, source_key) — вперемешку их разложит
            interleave_by_source. Останавливается, когда набрано _AUD_CAP свежих
            или источник кончился; факт упора в потолок фиксируется, чтобы итог
            не врал про «это вся аудитория».

            СОРТИРОВКА ИСТОЧНИКА ОБЯЗАНА БЫТЬ УНИКАЛЬНОЙ. Страницы берутся
            сдвигом (OFFSET), а порядок внутри РАВНЫХ значений Postgres не
            обещает: при неуникальной сортировке одна и та же строка попадает
            на две страницы, а другая не попадает ни на одну. Для спарсенной
            аудитории это не теория: `parsed_at DEFAULT now()` — время
            транзакции, поэтому у всех строк одного прогона парсера оно
            ОДИНАКОВОЕ, и ключ сортировки вырождается целиком. Повтор внутри
            прогона съедает `_seen_keys`, а пропуск не ловит никто: человек
            просто не получает приглашения, и итог при этом говорит, что
            аудитория вычитана до конца. Поэтому у каждого источника здесь
            сортировка заканчивается уникальным ключом (`id`, пара с bot_id).
            """
            nonlocal _source_exhausted
            out: list = []
            offset = 0
            while len(out) < _AUD_CAP:
                rows = await _safe_fetch(pool, sql + f" LIMIT {_PAGE} OFFSET {offset}", *args)
                if not rows:
                    return out
                offset += len(rows)
                for r in rows:
                    ref, skey = _row_to_ref(r)
                    if ref is None or not _fresh(ref):
                        continue
                    out.append((ref, skey))
                    if len(out) >= _AUD_CAP:
                        _source_exhausted = False
                        return out
                if len(rows) < _PAGE:
                    return out
            # Вышли по потолку пула, а не потому что источник кончился. Ветка
            # достижима, только если последняя страница дала ровно недостающее
            # число свежих целей, — но флаг честнее выставить здесь, чем
            # полагаться на то, что внутренняя проверка всегда сработает первой.
            _source_exhausted = False
            return out

        if source == "parsed":
            # Конкретный запуск парсера (мост «→ в инвайт»), иначе — вся аудитория.
            _pr = params.get("parse_run_id")
            try:
                _pr = int(_pr) if _pr else None
            except (TypeError, ValueError):
                _pr = None
            # Фильтры аудитории (только с username / не бот / premium / активные) —
            # те же, что в парсер-вью. Богатые колонки хранились, но инвайт их не
            # применял → в приглашение шли боты/удалённые/приватные без username.
            from services.audience_filters import parsed_audience_filters
            _af = params.get("aud_filters") or {}
            if _pr:
                _fsql, _fp = parsed_audience_filters(_af, base_params_count=2)
                _pairs = await _page_source(
                    "SELECT username, tg_user_id, source_username, source_id "
                    "FROM parsed_audiences "
                    f"WHERE owner_id=$1 AND parse_run_id=$2{_fsql} "
                    "ORDER BY parsed_at DESC, id DESC",
                    owner_id, _pr, *_fp)
            else:
                _fsql, _fp = parsed_audience_filters(_af, base_params_count=1)
                _pairs = await _page_source(
                    "SELECT username, tg_user_id, source_username, source_id "
                    "FROM parsed_audiences "
                    f"WHERE owner_id=$1{_fsql} ORDER BY parsed_at DESC, id DESC",
                    owner_id, *_fp)
            # Источник каждой цели известен (из какого канала её спарсили) —
            # раскладываем вперемешку, чтобы аккаунт не приглашал подряд сорок
            # человек из одного канала. Подробности — в interleave_by_source.
            user_refs = interleave_by_source(_pairs)
        elif source == "crm":
            from services.contacts_hub.legacy_crm import CRM_ROWS
            _pairs = await _page_source(
                f"SELECT username, tg_user_id, phone FROM {CRM_ROWS} c WHERE owner_id=$1 "
                "ORDER BY created_at DESC, id DESC", owner_id)
            for ref, _ in _pairs:
                (phones if str(ref).startswith("+") else user_refs).append(ref)
        elif source == "segment":
            # Единый движок сегментов (unified_contacts): сохранённый срез или
            # фильтры — тот же таргетинг, что у рассылки.
            from services.contacts_hub import repository as _crepo
            _filters = None
            _ssid = params.get("saved_segment_id")
            if _ssid:
                _filters = await _crepo.get_segment_filters(pool, owner_id, int(_ssid))
            if _filters is None:
                _filters = params.get("segment_filters") or {}
            seg_rows = await _crepo.resolve_segment(pool, owner_id, _filters, limit=_AUD_CAP)
            if len(seg_rows) >= _AUD_CAP:
                _source_exhausted = False
            # Номер — раньше голого id: по номеру пригласит любой аккаунт флота
            # (см. services/contacts_hub/invite_target).
            from services.contacts_hub.invite_target import invite_target as _inv_target
            for c in seg_rows:
                _ref = _inv_target(c)[1]
                if _ref is None or not _fresh(_ref):
                    continue
                (phones if str(_ref).startswith("+") else user_refs).append(_ref)
        elif source == "bot_users":
            _pairs = await _page_source(
                "SELECT DISTINCT bu.user_id, bu.bot_id FROM bot_users bu "
                "JOIN managed_bots mb ON mb.bot_id = bu.bot_id "
                "WHERE mb.added_by=$1 AND bu.is_active=TRUE "
                "ORDER BY bu.user_id, bu.bot_id",
                owner_id)
            # Разные боты — разные источники аудитории, раскладываем так же.
            user_refs = interleave_by_source(_pairs)
    else:
        # Список передан явно (бот-хендлер): те же два фильтра, тот же
        # регистронезависимый ключ — иначе поведение зависело бы от поверхности.
        user_refs = [r for r in user_refs if _fresh(r)]
        phones = [p for p in phones if _fresh(p)]

    if not user_refs and not phones:
        return {
            "status": "failed",
            "summary": f"⚠️ Аудитория пуста — нечего добавлять (источник: {source or 'не задан'})",
        } if not (_deduped or _opted_out) else {
            "status": "done", "ok": 0, "failed": 0, "left": 0,
            "summary": (
                (f"🚫 Все цели ({_opted_out}) в реестре «не приглашать» — новых нет."
                 if _opted_out and not _deduped else
                 f"♻️ Новых целей нет: уже приглашались в эту группу — {_deduped}"
                 + (f", в реестре «не приглашать» — {_opted_out}" if _opted_out else "")
                 + ". Соберите свежую аудиторию или отключите дедуп.")),
        }

    # account_ids is optional in the Mini App ("не выбрано = все активные"):
    # fall back to every active account that still has a usable session.
    if not account_ids:
        acc_rows = await _safe_fetch(
                pool,
            "SELECT id FROM tg_accounts WHERE owner_id=$1 AND is_active=TRUE "
            "AND session_str IS NOT NULL "
            "AND " + _acc_status.sql_not_dead(),
            owner_id,
        )
        account_ids = [r["id"] for r in acc_rows]

    if not account_ids:
        return {"status": "failed", "summary": "⚠️ Нет активных аккаунтов-инвайтеров с сессией"}

    # Размер цели: мини-апп присылает total_items=1 как заглушку, поэтому
    # реальную аудиторию объявляет исполнитель. Через общую дверь — на
    # возобновлении список короче (дедуп выбросил взятые цели), и запись
    # поверх уменьшала цель операции: см. _declare_total_items.
    await _declare_total_items(pool, op_id, len(user_refs) + len(phones))

    # Владелец может ПРИНУДИТЕЛЬНО взять рисковые аккаунты («если очень нужно»):
    # include_risky снимает МЯГКИЕ гейты — кулдаун и карантин риск-пульса. Жёсткие
    # (banned/spamblock/session_expired, мёртвый прокси) остаются: забаненный
    # аккаунт всё равно не пригласит, форсить его — только жечь. По умолчанию OFF.
    _include_risky = bool(params.get("include_risky"))
    # ВАЖНО: select_all_active фильтрует карантин риск-пульса ВНУТРИ себя по
    # respect_quarantine (по умолчанию True). Без передачи флага рисковые
    # (карантинные) аккаунты вырезались ещё здесь — и ветка include_risky ниже
    # их уже не видела (она лишь СЧИТАЛА форсированных среди оставшихся, но не
    # возвращала вырезанных). Поэтому «взять рисковые» не брал никого. Снимаем
    # оба мягких гейта — и кулдаун, и карантин — одним осознанным выбором.
    accounts = await resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(_i) for _i in account_ids],
        min_trust_score=0.0, respect_cooldown=not _include_risky,
        respect_quarantine=not _include_risky, op_class="invite")
    if not accounts:
        return {"status": "failed", "summary": await _no_accounts_summary(
            pool, owner_id, "invite", account_ids)}

    # Учёт задействования аккаунтов — чтобы честно объяснить «выбрал 28, работали 20»
    # (класс багов #4: молчаливый итог). _selected — сколько отобрано; _quarantined_n —
    # сколько снято риск-пульсом; _used_accounts заполняется в цикле.
    _selected_n = len(accounts)
    _quarantined_n = 0
    _used_accounts: set[int] = set()
    _daily_capped: set[int] = set()
    _noconnect_errs: list[str] = []   # тексты ошибок «не подключился» — для распознавания причины

    # Риск-пульс (Волна S/1B + M, fail-open): инвайт с флагнутого аккаунта = быстрый
    # бан. Отсеиваем карантинные; пустой результат НЕ обнуляет операцию.
    # include_risky (владелец форсит рисковых) отключает этот отсев осознанно.
    _risky_forced = 0
    # Карантин всего флота — ОДИН запрос на обе ветки ниже. Инвайт — самая
    # баноопасная операция продукта, и гейт перед ним раньше делал round-trip
    # на каждый аккаунт: на флоте в 200 аккаунтов двести запросов подряд ПЕРЕД
    # первым инвайтом. Хуже ожидания то, что проверка живёт под fail-open:
    # сбой читается как «аккаунт чист», и чем больше флот, тем вероятнее, что
    # гейт пропустит аккаунт с подтверждённым ограничением.
    try:
        _quar_ids = await _infra_mem.quarantined_accounts(
            pool, [a["id"] for a in accounts])
    except Exception:
        log_exc_swallow(log, f"mass_invite op={op_id}: quarantine check failed")
        _quar_ids = set()
    if _include_risky:
        # Считаем, сколько форсированных было бы отсеяно — для честного итога.
        _risky_forced = sum(1 for a in accounts if int(a["id"]) in _quar_ids)
        if _risky_forced:
            log.info("mass_invite op=%d: включены ПРИНУДИТЕЛЬНО %d рисковых аккаунтов "
                     "(include_risky) — карантин и кулдаун сняты владельцем",
                     op_id, _risky_forced)
    else:
        try:
            _kept = [a for a in accounts if int(a["id"]) not in _quar_ids]
            if _kept and len(_kept) != len(accounts):
                _quarantined_n = len(accounts) - len(_kept)
                log.info("mass_invite op=%d: пропущено %d аккаунтов в карантине",
                         op_id, _quarantined_n)
                accounts = _kept
        except Exception:
            log_exc_swallow(log, f"mass_invite op={op_id}: quarantine check failed")

    # Гейт готовности (fail-open): не инвайтить с неготовых аккаунтов — низкий
    # trust / нет прокси / spamblock / cooldown = инвайт с них = быстрый бан
    # молодого/слабого аккаунта. Порог min_trust_for_action('invite')=0.50.
    # Дополняет карантин (тот ловит недавние ОГРАНИЧЕНИЯ, этот — общую слабость).
    accounts = await _filter_unready_for_invite(pool, op_id, accounts)

    # Клейм аккаунтов под эту операцию — защита от AUTH_KEY_DUPLICATED («сессия
    # использовалась с двух IP одновременно»): берём атомарно только СВОБОДНЫЕ (не
    # занятые прогревом/другой операцией) и помечаем занятыми, чтобы никто не
    # подключил ту же сессию параллельно = мгновенный бан ключа. Инвайт был
    # единственным массовым исполнителем БЕЗ клейма (в отличие от strike/warmup/
    # publish). Освобождение — автоматически в finally _run_op_task
    # (release_operation_accounts по op_id), утечки claim нет.
    _busy_skipped = 0
    try:
        _free = await _claim_available_accounts(op_id, accounts, owner_id)
        _busy_skipped = len(accounts) - len(_free)
        if _busy_skipped:
            log.info("mass_invite op=%d: %d аккаунтов заняты другой операцией — пропущены",
                     op_id, _busy_skipped)
        accounts = _free
    except Exception:
        log_exc_swallow(log, f"mass_invite op={op_id}: claim accounts failed")

    if not accounts:
        # requeue, а не done/failed: раньше отправляло владельца перезапускать
        # операцию вручную — теперь живая очередь (см. _requeue_op_no_accounts)
        # сама стартует прогон, когда флот освободится, до 20 минут.
        return {
            "status": "requeue",
            "summary": ("⏸ Все подходящие аккаунты сейчас заняты другими операциями "
                        "(прогрев/страйк/другой инвайт) — операция в очереди, стартует "
                        "автоматически, когда флот освободится."),
        }

    # ── Цепочка каналов: с какого канала продолжаем ───────────────────────────
    # Продолжение (на следующий день или после перезапуска) начинает с канала,
    # на котором остановились, а не снова с переполненного главного.
    _main_ref = group
    _chain_key = _group_key
    _reserve: list = []           # каналы резерва, ещё не взятые (по порядку оператора)
    _cur_chan_id: int | None = None
    # id главного канала — узнаётся по ходу прогона (проверка прав, оценка
    # чата). Нужен дедупу: приватный канал массовый инвайт знает по ссылке,
    # а инвайт из бота — по id, и без общего ключа они не видели приглашённых
    # друг другом.
    _main_chan_id: int | None = None
    _chan_ok = 0                  # приглашено в ТЕКУЩИЙ канал этим прогоном
    # Реальное число участников текущего канала (из Telegram), а НЕ число
    # отправленных инвайтов. Ротация резерва идёт по нему: если часть
    # приглашённых вышла, дозабиваем канал до реального лимита, а не ротируем
    # рано. -1 = ещё не читали. _chan_members_at_ok — при каком _chan_ok читали
    # последний раз (чтобы не дёргать Telegram на каждом инвайте).
    _chan_members = -1
    _chan_members_at_ok = -1
    _chan_switches = 0
    _chan_trail: list = []        # для итога: [{"ref","ok","why"}]
    _main_needs_switch = False    # главный уже заполнен прошлым прогоном
    _main_prev_status = ""
    _main_prepared = False
    if _use_overflow:
        try:
            _crow = await _ovf.chain_rows(pool, owner_id, _chain_key)
            _busy = await _ovf.busy_channel_ids(pool, owner_id, _chain_key)
            _reserve = [c for c in await _ovf.load_reserve(pool, owner_id, _reserve_ids)
                        if int(c["channel_id"]) not in _busy]
            _act = next((r for r in reversed(_crow)
                         if r["status"] == _ovf.ST_ACTIVE and r["channel_ref"] != _main_ref),
                        None)
            _main_prepared = any(r["channel_ref"] == _main_ref and r["prepared"] for r in _crow)
            if _act:
                group = _act["channel_ref"]
                _cur_chan_id = int(_act["channel_id"]) if _act.get("channel_id") else None
                _reserve = [c for c in _reserve if int(c["channel_id"]) != _cur_chan_id]
                log.info("mass_invite op=%d: цепочка каналов — продолжаем в %s",
                         op_id, group[:80])
            else:
                _mrow = next((r for r in _crow if r["channel_ref"] == _main_ref), None)
                if _mrow and _mrow["status"] != _ovf.ST_ACTIVE:
                    _main_needs_switch = True
                    _main_prev_status = _mrow["status"]
            if not _reserve and not _act:
                log.info("mass_invite op=%d: резерв каналов пуст (все уже заняты)", op_id)
        except Exception:
            # Учёт цепочки недоступен (нет таблицы, сбой БД) — инвайт в главный
            # канал всё равно работает, просто без переливания.
            log_exc_swallow(log, f"mass_invite op={op_id}: overflow chain load failed")
            _use_overflow = False
    _chan_trail.append({"ref": group, "ok": 0, "why": ""})

    # ── «Мать-Дочка»: подменяем group дочерней, пока она жива ──────────────────
    _mother_ref = group if _use_daughter else ""
    _daughter_id: int | None = None
    _daughter_rotations = 0
    _showcase_id: int | None = None
    _showcase_ref = ""
    if _use_showcase:
        _sc = await showcase_layer.get_or_create(
            pool, owner_id, _mother_ref, dict(accounts[0]))
        if _sc.get("ok"):
            _showcase_id = _sc["id"]
            _showcase_ref = _sc["showcase_ref"]
            log.info("mass_invite op=%d: включена витрина — дочерняя ведёт в буфер, "
                     "а не в боевой канал", op_id)
        else:
            # Витрина не поднялась — это не повод ронять прогон, но и молчать
            # нельзя: владелец рассчитывал на защиту от всплеска, а её нет.
            log.warning("mass_invite op=%d: витрина не создана (%s) — дочерняя "
                        "ведёт прямо в мать", op_id, _sc.get("error"))
            _use_showcase = False
    if _use_daughter:
        _dg = await daughter_groups.get_or_create_active(
            pool, owner_id, _mother_ref, dict(accounts[0]), redirect_ref=_showcase_ref)
        if not _dg.get("ok"):
            return {"status": "failed",
                    "summary": f"⚠️ Не удалось подготовить дочернюю группу: {_dg.get('error')}"}
        group = _dg["group_ref"]
        _daughter_id = _dg["id"]
        log.info("mass_invite op=%d: инвайт идёт в дочернюю группу (мать %s)",
                 op_id, _mother_ref[:80])

    async def _rotate_daughter(reason: str) -> bool:
        """Дочерняя группа сгорела: пробуем следующую вместо остановки прогона.

        True — group заменена, можно продолжать текущий прогон. False — не в
        режиме дочерних групп, лимит ротаций исчерпан или создание не вышло;
        вызывающий код останавливает прогон как раньше (group_broken).
        """
        nonlocal group, _daughter_id, _daughter_rotations
        if not _use_daughter or _daughter_id is None:
            return False
        if _daughter_rotations >= daughter_groups.MAX_ROTATIONS_PER_RUN:
            log.warning("mass_invite op=%d: лимит ротаций дочерних групп исчерпан (%d)",
                        op_id, daughter_groups.MAX_ROTATIONS_PER_RUN)
            return False
        await daughter_groups.mark_burned(pool, _daughter_id, reason)
        _creator = next((a for a in accounts if int(a["id"]) not in retired), accounts[0])
        _dg = await daughter_groups.get_or_create_active(
            pool, owner_id, _mother_ref, dict(_creator), redirect_ref=_showcase_ref)
        if not _dg.get("ok"):
            log.warning("mass_invite op=%d: следующую дочернюю группу создать не удалось: %s",
                        op_id, _dg.get("error"))
            return False
        _daughter_rotations += 1
        group = _dg["group_ref"]
        _daughter_id = _dg["id"]
        log.info("mass_invite op=%d: дочерняя группа сожжена (%s) — переключились на новую",
                 op_id, reason[:120])
        return True

    # Аккаунты, получившие флуд в этом прогоне: им нельзя поручать ни промоут-
    # трюк, ни рассылку ссылки в конце — они под действующим ограничением.
    _flooded_ids: set[int] = set()
    # Добавлены через админку (метод «через админку» или промоут-трюк), но права
    # снять не удалось — оператор обязан узнать: посторонний человек остался
    # админом его канала.
    _admins_left: list = []
    _promoter_rest_until = [0.0]   # монотонные часы: до каких пор не звать промоутера

    def _promoter_resting() -> bool:
        """Промоутер получил флуд в этом прогоне или сейчас на паузе Telegram."""
        if _promoter is None:
            return False
        _pid = int(_promoter["id"])
        if _pid in _flooded_ids or time.monotonic() < _promoter_rest_until[0]:
            return True
        if _include_risky:
            # Владелец осознанно взял аккаунты под кулдауном — старый кулдаун
            # промоутера не повод молча выключать выдачу прав на весь прогон.
            return False
        try:
            from services.flood_engine import is_account_cooling
            return bool(is_account_cooling(_pid))
        except Exception:
            return False

    def _promoter_flooded() -> None:
        """Промоутер получил паузу на выдаче прав — не трогать его, пока она идёт."""
        if _promoter is None:
            return
        try:
            from services.flood_engine import seconds_until_ready
            _wait = float(seconds_until_ready(int(_promoter["id"])))
        except Exception:
            _wait = 0.0
        _promoter_rest_until[0] = time.monotonic() + max(60.0, _wait)

    async def _note_short_floods(acc_id: int, secs_list) -> None:
        """Записать в пульс короткие паузы, которые движок пережил на месте."""
        if not secs_list:
            return
        try:
            from services.flood_engine import record_flood
            for _s in secs_list:
                if int(_s or 0) > 0:
                    await record_flood(pool, int(acc_id), wait_seconds=int(_s),
                                       action_type="invite", operation_id=op_id)
        except Exception:
            log_exc_swallow(log, "mass_invite: short flood record failed")

    async def _rest_invite_account(acc_id: int, res: dict) -> None:
        """Дать флагнутому/зафлуженному инвайт-аккаунту cooldown через ЕДИНЫЙ
        flood-сигнал. Без этого переключение внутри операции недостаточно: флаг
        живёт на аккаунте, и следующая операция сразу его добьёт (anti-detection).
        PeerFlood → 48ч; длинный FloodWait → ровно на длительность флуда."""
        if res.get("peer_flood") or res.get("flood_wait"):
            _flooded_ids.add(int(acc_id))
        try:
            from services.flood_engine import record_peer_flood, record_flood
            if res.get("peer_flood"):
                await record_peer_flood(pool, acc_id, "invite", op_id)
            elif res.get("flood_wait"):
                await record_flood(pool, acc_id, wait_seconds=int(res["flood_wait"]),
                                   action_type="invite", operation_id=op_id)
        except Exception:
            log_exc_swallow(log, "mass_invite: rest-account cooldown failed")

    def _invite_pause(acc_id: int) -> float:
        """Адаптивная пауза перед следующим батчем ЭТОГО аккаунта.

        Раньше пауза была фиксированной: 3с × множитель режима, одинаковая для
        всех аккаунтов и не меняющаяся от их состояния. Это ровно то, что делают
        конкуренты, и это палевно: ровный интервал у десятков аккаунтов — сам по
        себе координационный признак.

        Теперь темп считает `flood_engine.recommended_delay(acc, "invite")`,
        который уже учитывает: базовую ставку действия, ВЫУЧЕННУЮ поправку по
        прошлым флудам этого аккаунта, хвост активного cooldown, затухание
        штрафа со временем и глобальный флотовый темп (pacing_engine). Поверх
        накладывается `gaussian_delay` — интервалы получаются неровными
        (18/31/24/42…), как у живого человека, а не по метроному.

        Режим пользователя (slow/normal/fast) остаётся СМЕЩЕНИЕМ поверх расчёта,
        а не заменой: «быстро» ускоряет относительно безопасного темпа, но не
        отменяет ни cooldown, ни выученный штраф.
        Сбой движка → прежняя фиксированная пауза (темп важнее, чем упасть).
        """
        try:
            from services import flood_engine as _fe
            base = _fe.recommended_delay(int(acc_id), "invite")
            base = max(1.0, base * _pace_mult)
            return _fe.gaussian_delay(base, spread=0.22, minimum=1.0, maximum=900.0)
        except Exception:
            log.debug("mass_invite: adaptive pause unavailable, using fixed")
            return _batch_delay

    async def _humanize(acc: dict) -> None:
        """Разбавить след аккаунта человеческим действием между батчами.

        Адаптивная пауза делает РИТМ похожим на человеческий, но не меняет
        состава следа: аккаунт, у которого в API только InviteToChannel × N,
        отделяется от живого тривиально — по набору вызовов, а не по их темпу.
        Поэтому в паузу иногда вплетается обычное действие клиента (онлайн,
        список диалогов, чтение своего диалога).

        Сбой здесь не имеет права влиять на инвайт: это улучшение следа, а не
        обязательство. Модуль сам ничего не бросает, но мы страхуемся и тут.
        """
        try:
            from services import invite_behavior
            done = await invite_behavior.humanize(dict(acc))
            if done:
                log.debug("mass_invite op=%d acc=%s: вплетено действие %s",
                          op_id, acc.get("id"), done)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("mass_invite: humanize failed acc=%s", acc.get("id"))

    async def _invite_learn_ok(acc_id: int, ok_count: int) -> None:
        """Замкнуть петлю обучения: успешный батч снижает риск-штраф аккаунта.

        Без этого система умела только НАКАЗЫВАТЬ (record_flood), но никогда не
        реабилитировала: аккаунт, однажды словивший флуд, навсегда оставался
        «медленным», даже отработав сотни инвайтов без единой проблемы.
        """
        if ok_count <= 0:
            return
        try:
            from services.flood_engine import record_success
            await record_success(int(acc_id), "invite")
        except Exception:
            log.debug("mass_invite: record_success failed acc=%s", acc_id)

    total_ok, total_fail = 0, 0
    _already_in_total = 0   # уже были в чате — показываем отдельно, не как инвайт
    all_users = list(user_refs)
    all_phones = list(phones)

    # ── Продвинутый режим: автовыдача админки инвайтерам + промоут-трюк ────────
    # Инвайт в КАНАЛ вообще невозможен без прав админа у инвайтера, а часть целей
    # блокирует прямой инвайт приватностью. Поэтому: (1) находим аккаунт-создателя/
    # админа чата и выдаём остальным инвайтерам право invite_users; (2) цели,
    # отклонённые приватностью, добавляем «промоут-трюком» (выдать/снять админку)
    # аккаунтом с правом add_admins. Оба шага опциональны и fail-open.
    _promoter = None            # (acc_dict) — аккаунт с правами выдавать админку
    _privacy_blocked: list = []  # цели, отклонённые приватностью (для промоут-трюка)
    _promoted_n = 0
    # Ротация мест админа: у чата ограниченное число мест админа разом
    # (Telegram: CHAT_ADMINS_TOO_MUCH, на практике порядка полусотни) — флот
    # почти всегда больше. Полный цикл на аккаунт: вступил по ссылке → получил
    # права НЕПОСРЕДСТВЕННО перед своим батчем (не всем сразу и не впрок) →
    # пригласил → отдал права И вышел из чата, как только отработал (см.
    # _release_admin_seat/_leave_after_seat_release ниже) — следующий в очереди
    # тут же занимает освободившееся место. _admin_seats — кто СЕЙЧАС держит
    # место (наполняется при каждом успешном промоуте — и в первичной раздаче
    # ПЕРВОГО круга, и «на лету»); _admin_seats_freed — счётчик для честного
    # итога.
    _admin_seats: set[int] = set()
    _admin_seats_freed = 0
    _promote_failed = 0          # инвайтеры, кому промоут вернул False/ошибку (не участник/нет прав)
    _promote_no_uid = 0          # инвайтеры, чей user_id не удалось получить (промоут пропущен)
    _promote_final_refusal = ""  # окончательный отказ промоутера на старте (no_add_admins/rights_forbidden)
    _promote_skipped_no_admin = False  # ни один аккаунт не админ чата → некому выдать право
    _acc_uid: dict = {}          # id аккаунта → tg_user_id (для промоута; наполняется ниже)
    # id аккаунта → его собственный словарь (session_str и т.п.) — нужен, чтобы
    # ОТРАБОТАВШИЙ своё место админа аккаунт мог выйти из чата САМ (leave_channel
    # коннектится под его же сессией, не под сессией промоутера). Ротация мест
    # «вступил по ссылке → получил права → пригласил → вышел» требует знать,
    # ЧЕЙ session_str освобождать, а не только чей user_id снимать с админки.
    _acc_by_id: dict = {int(a["id"]): a for a in accounts}
    # Сколько раз пробовали выдать права каждому инвайтеру по ходу прогона.
    # Было множеством («уже пробовали») — одна осечка по сети/флуду промоутера
    # стоила аккаунта на весь прогон (в отчёте: «N аккаунтов без прав выведены
    # из круга»). Считаем попытки, потолок — против зацикливания.
    #
    # Потолка мало: повторять надо ТОЛЬКО временные отказы. Самый частый —
    # not_participant: Telegram не успевает зарегистрировать вступление, и
    # промоутер честно отвечает «не участник». Отказ «у промоутера нет права
    # add_admins» окончательный, попытки на него тратить нельзя. Причину даёт
    # promote_to_admin_ex.
    from services.invite_recovery import (
        promote_retry_allowed as _irec_promote_retry_allowed,
        MAX_ADMIN_SEAT_WAIT_ATTEMPTS as _MAX_ADMIN_SEAT_WAIT_ATTEMPTS,
    )
    _no_rights_on_demand: dict = {}
    _auto_promote = params.get("auto_promote", True)
    _promote_trick = params.get("promote_trick", True)
    # Метод «ссылка в ЛС» вообще не требует прав админа — человек вступает сам.
    # Поэтому вся возня с промоутером/автовыдачей админки для него пропускается.
    if _invite_method == "link":
        _auto_promote = False
        _promote_trick = False

    async def _reconcile_channel_admins(reason: str = "") -> int:
        """Свериться с РЕАЛЬНЫМ списком админов канала и снять+вывести ВЕСЬ флот,
        оставшийся висеть в админах, — а не только места ЭТОГО прогона.

        Жалоба владельца: «после каждого инвайтинга весь мой флот в списке
        администраторов, он не покидает канал/чат и забивает ~50 мест — инвайтить
        через админку некуда». Корень: _admin_seats живёт в памяти ОДНОГО прогона;
        цепочка-продолжение (следующий день) и аварийно оборванный прогон
        оставляют инвайтеров админами, а новый прогон про них ничего не знает и
        их места не чистит — админы копятся прогонами.

        Поэтому опираемся на ИСТИНУ Telegram, а не на память процесса: берём
        реальный список админов промоутером и снимаем тех, кто ОДНОВРЕМЕННО:
          • принадлежит флоту владельца (tg_user_id есть в его tg_accounts),
          • НЕ создатель канала и НЕ сам промоутер,
          • носит подпись нашего промоута инвайтера (anonymous + invite_users,
            без change_info/post_messages) — так НЕ трогаем со-админов, которых
            владелец назначил вручную с полными правами.
        Права снимаем ПАЧКОЙ через промоутера (место освобождается сразу, даже
        если аккаунт мёртв и выйти сам не сможет), затем каждый живой выходит
        своей сессией. Best-effort: сбой сверки не роняет прогон."""
        nonlocal _admin_seats_freed
        if _promoter is None or _invite_method == "link":
            return 0
        from services import account_manager as _am_rec
        try:
            admins = await asyncio.wait_for(
                _am_rec.get_channel_admins(
                    _promoter["session_str"], group, _acc=dict(_promoter)),
                timeout=60)
        except Exception as _ge:
            log.debug("mass_invite op=%d: get_channel_admins failed: %s", op_id, _ge)
            return 0
        if not admins:
            return 0
        _promoter_uid = _acc_uid.get(int(_promoter["id"]))
        # Все user_id из реального списка админов → спрашиваем БД, кто из них наш
        # флот (чужих админов канала НЕ трогаем ни при каких условиях).
        _all_uids = [int(a.get("user_id") or 0) for a in admins if a.get("user_id")]
        rows = await _safe_fetch(
            pool, "SELECT id, tg_user_id FROM tg_accounts "
            "WHERE owner_id=$1 AND tg_user_id = ANY($2::bigint[])",
            owner_id, _all_uids) or []
        fleet_by_uid = {int(r["tg_user_id"]): int(r["id"])
                        for r in rows if r.get("tg_user_id")}
        # Чистое ядро отбора (без сети/БД) — тестируется изолированно: именно
        # оно решает, КОГО снять, и ошибка здесь стоила бы разжалования чужого
        # админа или создателя.
        targets = _select_reconcile_admin_targets(
            admins, _promoter_uid, set(fleet_by_uid))
        if not targets:
            return 0
        try:
            res = await asyncio.wait_for(
                _am_rec.demote_from_admin_batch(
                    _promoter["session_str"], group, targets, _acc=dict(_promoter)),
                timeout=120)
            _demoted = sum(1 for v in res.values() if v)
        except Exception as _de:
            log.debug("mass_invite op=%d: reconcile demote failed: %s", op_id, _de)
            _demoted = 0
        _admin_seats_freed += _demoted
        _leave_ids = [fleet_by_uid[u] for u in targets]
        for _aid in _leave_ids:
            _admin_seats.discard(_aid)  # место этого прогона больше не держат
        # Выход из канала — своей сессией у каждого. Для аккаунтов этого прогона
        # сессия уже в _acc_by_id; «наследных» (прошлый прогон) дочитываем и
        # дешифруем через resource_selector.
        _sess_map: dict[int, dict] = {
            aid: _acc_by_id[aid] for aid in _leave_ids
            if aid in _acc_by_id and _acc_by_id[aid].get("session_str")}
        _need = [aid for aid in _leave_ids if aid not in _sess_map]
        if _need:
            try:
                _sel = await resource_selector.select_all_active(
                    pool, owner_id, include_ids=_need, min_trust_score=0.0,
                    respect_cooldown=False)
                for _s in (_sel or []):
                    if _s.get("session_str"):
                        _sess_map[int(_s["id"])] = _s
            except Exception:
                log_exc_swallow(log, f"mass_invite op={op_id}: reconcile session fetch")

        async def _leave_one(_acc):
            try:
                await asyncio.wait_for(
                    _am_rec.leave_channel(_acc["session_str"], group, _acc=dict(_acc)),
                    timeout=30)
            except Exception as _le:
                log.debug("mass_invite op=%d acc=%s: reconcile leave failed: %s",
                          op_id, _acc.get("id"), _le)
        if _sess_map:
            await asyncio.gather(*(_leave_one(a) for a in _sess_map.values()),
                                 return_exceptions=True)
        log.info("mass_invite op=%d: сверка админов%s — снято с %d инвайтеров флота "
                 "(из %d админов канала)", op_id, f" ({reason})" if reason else "",
                 _demoted, len(admins))
        if _demoted:
            await _journal_write(
                pool, "INSERT INTO operation_log(op_id, step_num, target, status, message) "
                "VALUES($1,0,'reconcile','ok',$2)", op_id,
                f"сверка админов: снято право и выведено из чата {_demoted} инвайтеров "
                "флота, оставшихся с прошлых прогонов — освобождены места админа",
                log_ctx=f"mass_invite op={op_id}", where="reconcile")
        return _demoted

    async def _view_after_join(acc: dict) -> None:
        """Оставить просмотры на последних постах сразу после вступления.

        Анти-бан (решение владельца): «когда мы вступаем в канал — Telegram
        видит, что мы не оставляем просмотров на постах, а это триггер для
        бана». Живой человек, зайдя в канал, листает последние посты. Делаем
        это ПОСЛЕ того, как join_channel вернулся (сессия аккаунта освобождена —
        никакой второй связи на одном auth-key), небольшой партией постов, чтобы
        не раздувать задержку прогона. Best-effort: сбой не влияет на инвайт."""
        if not acc or not acc.get("session_str"):
            return
        try:
            from services import account_manager as _am_v
            await asyncio.wait_for(
                _am_v.view_recent_posts(acc["session_str"], group, _acc=dict(acc), limit=3),
                timeout=45)
        except Exception as _vje:
            log.debug("mass_invite op=%d acc=%s: view_after_join failed: %s",
                      op_id, acc.get("id"), _vje)

    # Главный канал уже заполнен прошлым прогоном — раздавать в нём права и
    # вводить туда инвайтеров незачем: прогон сразу уйдёт в канал резерва, а
    # права там выдаются по ходу.
    if (_auto_promote or _promote_trick) and accounts and not _main_needs_switch:
        from services import mass_inviter_engine as _inv
        from services import account_manager
        # tg_user_id инвайтеров — кого промоутить (в _ACC_COLS их нет).
        _uid_rows = await _safe_fetch(
            pool, "SELECT id, tg_user_id FROM tg_accounts WHERE owner_id=$1 AND id=ANY($2::bigint[])",
            owner_id, [int(a["id"]) for a in accounts])
        _acc_uid = {int(r["id"]): r["tg_user_id"] for r in (_uid_rows or []) if r.get("tg_user_id")}
        # Ищем промоутера: первый аккаунт-создатель или админ с add_admins.
        # _admin_probe_ok: хоть один аккаунт РЕАЛЬНО подключился и ответил о правах.
        # Без этого нельзя утверждать «админа нет» — возможно, флот просто не
        # подключился (тогда причина в сессии/сети, а не в отсутствии прав).
        _admin_probe_ok = False
        for a in accounts:
            try:
                st = await asyncio.wait_for(
                    _inv.channel_admin_status(a["session_str"], dict(a), group),
                    timeout=45)
            except Exception:
                continue
            if st.get("ok"):
                _admin_probe_ok = True
                if st.get("channel_id") and group == _main_ref and not _main_chan_id:
                    _main_chan_id = int(st["channel_id"])
                if _chan_members < 0 and int(st.get("participants", -1)) >= 0:
                    _chan_members = int(st["participants"])
                    _chan_members_at_ok = _chan_ok
                if st.get("can_promote"):
                    _promoter = a
                    break
        # Перед раздачей админки ЭТОМУ прогону — свериться с реальным списком
        # админов и снять флот, оставшийся с прошлых прогонов/оборванных запусков.
        # Освобождает места админа ДО того, как прогон начнёт промоутить свой
        # первый круг (иначе ~50 мест забиты «наследными» инвайтерами — жалоба
        # владельца «весь флот в админах, инвайтить через админку некуда»).
        if _promoter is not None:
            try:
                await _reconcile_channel_admins("старт прогона")
            except Exception:
                log_exc_swallow(log, f"mass_invite op={op_id}: стартовая сверка админов")
        if _promoter is None and _admin_probe_ok:
            # Аккаунты подключились и ответили — но ни у кого нет права промоута.
            _promote_skipped_no_admin = bool(_auto_promote)
            await _journal_write(
                pool, "INSERT INTO operation_log(op_id, step_num, target, status, message) "
                "VALUES($1,0,'promote','skip',$2)", op_id,
                "автовыдача админки пропущена: ни один инвайтер не создатель/админ чата "
                "с правом «Назначать админов». Сделайте один аккаунт админом чата.")
        elif _promoter is None:
            # Ни один аккаунт не подключился → проверить права было невозможно.
            # НЕ утверждаем «админа нет» (это ввело бы в заблуждение — как в жалобе,
            # где админ был, но флот не подключился). Причину покажет блок сессии/сети.
            await _journal_write(
                pool, "INSERT INTO operation_log(op_id, step_num, target, status, message) "
                "VALUES($1,0,'promote','skip',$2)", op_id,
                "проверка прав админа не выполнена: ни один аккаунт не подключился "
                "(см. причину «сессия/сеть»). Права admin могли быть — но проверить их "
                "без подключения нельзя.")
        elif _auto_promote:
            # Заранее выдаём права НЕБОЛЬШОЙ партии — ровно тем, кто реально
            # сядет инвайтить в первом же круге, а не всему выбранному флоту.
            #
            # Жалоба владельца: флот больше лимита чата на число админов (у
            # Telegram он в районе 50) — упреждающая раздача ВСЕМ выжигала
            # места админа на аккаунтах, до которых очередь дойдёт нескоро
            # (или не дойдёт вовсе — суточный бюджет мог быть уже исчерпан, и
            # именно так продолжение операции раздавало админку заново людям,
            # которым она уже была не нужна). Права нужны инвайтеру НЕПОСРЕДСТВЕННО
            # перед тем, как он начинает приглашать, а не при вступлении впрок.
            #
            # Партия ограничена ёмкостью одного круга (_INVITE_PARALLEL, тот же
            # параметр, что ниже держит параллельность самого инвайта) — ровно
            # столько мест единовременно и нужно. Остаток флота получает права
            # «на лету» реактивно (см. ветку res.get("no_rights") ниже) —
            # именно тогда, когда до него дошла очередь и бюджет дня не нулевой.
            import os as _os_promote_cap
            try:
                _promote_upfront_cap = max(1, int(_os_promote_cap.getenv("INVITE_PARALLEL", "4")))
            except (TypeError, ValueError):
                _promote_upfront_cap = 4
            _admin_cap_hit = False
            _promoted_upfront = 0
            for a in accounts:
                if int(a["id"]) == int(_promoter["id"]):
                    continue
                if _admin_cap_hit or _promoted_upfront >= _promote_upfront_cap:
                    # Дальше пытаться бессмысленно (упёрлись в потолок чата) или
                    # уже не нужно (первый круг обеспечен) — И дорого: join+promote
                    # на каждый лишний аккаунт стоит секунды впустую при большом
                    # флоте. Остаток получит права «на лету» — по очереди, по
                    # мере того как ротация освобождает места (см. ниже,
                    # ветка res.get("no_rights") и "admins_too_much").
                    break
                _u = _acc_uid.get(int(a["id"]))
                if not _u:
                    # tg_user_id не заполнен (частый случай при импорте сессий) —
                    # промоутить по id некого. Раньше аккаунт молча пропускался, и
                    # автовыдача админки тихо не срабатывала → инвайтер без прав.
                    # Резолвим id вживую по его же сессии, сохраняем и используем.
                    try:
                        _u = await asyncio.wait_for(
                            account_manager.resolve_self_user_id(a["session_str"], dict(a)),
                            timeout=30)
                    except Exception:
                        _u = None
                    if _u:
                        _acc_uid[int(a["id"])] = int(_u)
                        await _safe_execute(
                            pool, "UPDATE tg_accounts SET tg_user_id=$2 "
                            "WHERE id=$1 AND (tg_user_id IS NULL OR tg_user_id=0)",
                            int(a["id"]), int(_u))
                if not _u:
                    _promote_no_uid += 1
                    continue
                # КЛЮЧЕВОЕ: promote_to_admin требует, чтобы инвайтер УЖЕ БЫЛ
                # участником чата (иначе UserNotParticipantError → False). Для
                # публичного @канала аккаунт сам не вступает (в отличие от
                # приват-ссылки, где ImportChatInvite вступает). Без этого шага
                # админка не выдавалась и инвайтил только создатель. Присоединяем
                # инвайтера к цели ДО выдачи прав (best-effort; уже-участник = ok).
                try:
                    await asyncio.wait_for(
                        account_manager.join_channel(a["session_str"], group, _acc=dict(a)),
                        timeout=45)
                    await asyncio.sleep(random.uniform(1.0, 2.0))
                    # Анти-бан: оставить просмотры на постах сразу после вступления.
                    await _view_after_join(a)
                except Exception:
                    log.debug("mass_invite op=%d: pre-promote join acc=%s failed",
                              op_id, a.get("id"))
                try:
                    okp, _pr_reason = await asyncio.wait_for(
                        account_manager.promote_to_admin_ex(
                            _promoter["session_str"], group, int(_u),
                            _acc=dict(_promoter), invite_users=True, post_messages=False,
                            # Метод «admin»: инвайтер сам добавляет цели промоут-трюком,
                            # значит ему нужно право «Назначать админов» (add_admins),
                            # а не только invite_users.
                            add_admins=(_invite_method == "admin"),
                            # Анонимный админ не подписывается своим именем — всплеск
                            # свежепромоутнутых видимых инвайтеров сам по себе заметный
                            # сигнал для участников/детекта чата.
                            anonymous=True, pool=pool),
                        timeout=_PROMOTE_CALL_TIMEOUT_S)
                    if okp:
                        _promoted_n += 1
                        _promoted_upfront += 1
                        _admin_seats.add(int(a["id"]))
                    else:
                        _promote_failed += 1
                        if _pr_reason == "admins_too_much":
                            _admin_cap_hit = True
                        elif _pr_reason == "flood":
                            # Промоутер на паузе Telegram: дальше раздавать права
                            # подряд — эскалация. Остальные получат их «на лету»,
                            # когда пауза пройдёт.
                            _promoter_flooded()
                            break
                        elif _pr_reason in _PROMOTER_FINAL_REFUSALS:
                            # Окончательный отказ ПРОМОУТЕРА: у следующего
                            # аккаунта будет ровно тот же ответ — не жжём его
                            # запросы впустую.
                            _promote_final_refusal = _pr_reason
                            break
                    await asyncio.sleep(random.uniform(1.5, 3.0))
                except Exception as _pe:
                    _promote_failed += 1
                    log.debug("mass_invite op=%d: promote acc=%s failed: %s", op_id, a.get("id"), _pe)
            _rights_word = "invite_users+add_admins" if _invite_method == "admin" else "invite_users"
            _promote_msg = (
                f"выдана админка ({_rights_word}) {_promoted_n} инвайтерам через "
                f"аккаунт #{_promoter['id']} — только первому кругу, остальные получат "
                "права по очереди, по мере отработки батча текущими")
            if _promote_no_uid:
                _promote_msg += (f"; {_promote_no_uid} пропущено — не удалось получить их user_id "
                                 "(переавторизуйте эти аккаунты)")
            if _promote_failed:
                _promote_msg += (f"; {_promote_failed} не выдана — промоутер без права "
                                 "«Назначать администраторов» или аккаунт не вступил в чат")
            if _promote_final_refusal == "rights_forbidden":
                _promote_msg += (f"; аккаунт #{_promoter['id']} не может передать право "
                                 "«Добавлять участников» — админ выдаёт только те права, "
                                 "что есть у него самого: дайте ему это право или "
                                 "сделайте промоутером создателя чата")
            elif _promote_final_refusal == "no_add_admins":
                _promote_msg += (f"; у аккаунта #{_promoter['id']} нет права "
                                 "«Назначать администраторов» в этом чате")
            if _admin_cap_hit:
                _promote_msg += (f"; у чата закончились места админа ({len(_admin_seats)}) — "
                                 "остальные аккаунты получат права по очереди, по мере того как "
                                 "отработавшие свой батч их освобождают")
            await _journal_write(
                pool, "INSERT INTO operation_log(op_id, step_num, target, status, message) "
                "VALUES($1,0,'promote','ok',$2)", op_id, _promote_msg)

    # Оформление главного канала тем же набором (описание/пост), что получат
    # каналы резерва, — один раз на цепочку (повтор продолжения не дублирует
    # пост). Делает промоутер: он админ чата. Оформить можно только публичный
    # канал (@username): приватную ссылку без id канала не разрезолвить для
    # редактирования — такой канал оператор оформляет сам.
    _main_setup_note = ""
    if _use_overflow and group == _main_ref and not _main_needs_switch:
        _main_uname = str(_main_ref).strip()
        _main_uname = _main_uname.lstrip("@") if _main_uname.startswith("@") else ""
        _do_setup = bool(_ch_setup) and _setup_main and not _main_prepared
        if _do_setup and _promoter is not None and _main_uname:
            try:
                _mp = await asyncio.wait_for(_ovf.prepare_channel(
                    dict(_promoter), {"channel_id": 0, "access_hash": 0,
                                      "username": _main_uname}, _ch_setup), timeout=180)
            except Exception as _mpe:
                _mp = {"ok": False, "error": str(_mpe)[:80]}
            if _mp.get("ok"):
                _main_prepared = True
                _main_setup_note = ("оформлен: " + ", ".join(_mp.get("done") or [])
                                    if _mp.get("done") else "")
                if _mp.get("warnings"):
                    _main_setup_note += (" · " if _main_setup_note else "") + \
                        "; ".join(_mp["warnings"])
            else:
                _main_setup_note = f"не оформлен: {_mp.get('error')}"
        elif _do_setup:
            _main_setup_note = ("не оформлен: нужен публичный @канал и аккаунт-админ "
                                "в операции — оформите главный канал вручную")
        await _ovf.mark(pool, owner_id, _chain_key, _main_ref, None, _ovf.ST_ACTIVE,
                        prepared=_main_prepared or None, op_id=op_id)

    async def _switch_channel(reason: str, status: str) -> bool:
        """Канал исчерпан — перейти в следующий пустой канал резерва.

        Отмечает текущий канал в цепочке (full — лимит, burned — флуд/закрыт),
        отдаёт места админа в старом канале, оформляет следующий канал резерва
        его же админом, находит в нём промоутера и возвращает в круг аккаунты,
        выбывшие только из-за прав (в новом канале они получат права заново).

        True — group заменена, прогон продолжается. False — переливание
        выключено, резерв кончился или исчерпан потолок переходов.
        """
        nonlocal group, _promoter, _invite_link, _cur_chan_id, _chan_ok
        nonlocal _chan_switches, _chan_members, _chan_members_at_ok
        if not _use_overflow or _chan_switches >= _ovf.MAX_SWITCHES_PER_RUN:
            return False
        await _ovf.mark(pool, owner_id, _chain_key, group, _cur_chan_id, status,
                        ok_delta=_chan_ok, reason=reason, op_id=op_id)
        _chan_ok = 0
        _chan_members = -1          # новый канал — реальное число ещё не знаем
        _chan_members_at_ok = -1
        _chan_trail[-1]["why"] = reason
        if _admin_seats:
            await _release_admin_seats_batch(list(_admin_seats))
        while _reserve:
            ch = _reserve.pop(0)
            _cid = int(ch["channel_id"])
            if await _ovf.taken_elsewhere(pool, owner_id, _chain_key, _cid):
                _chan_trail.append({"ref": ch.get("title") or str(_cid), "ok": 0,
                                    "why": "пропущен: уже занят другой кампанией"})
                continue
            _adm = next((a for a in accounts if int(a["id"]) == int(ch["acc_id"])), None)
            if _adm is None:
                # Админ канала не в операции — берём его в неё через тот же клейм,
                # что и весь флот: подключать сессию, занятую другой операцией,
                # нельзя (AUTH_KEY_DUPLICATED).
                try:
                    _sel = await resource_selector.select_all_active(
                        pool, owner_id, include_ids=[int(ch["acc_id"])],
                        min_trust_score=0.0, respect_cooldown=False)
                    _got = await _claim_available_accounts(op_id, _sel or [], owner_id)
                except Exception:
                    _got = []
                if _got:
                    _adm = _got[0]
                    accounts.append(_adm)
                    _acc_by_id[int(_adm["id"])] = _adm
            if _adm is None:
                log.warning("mass_invite op=%d: канал резерва %s пропущен — его админ "
                            "занят или недоступен", op_id, _cid)
                _chan_trail.append({"ref": ch.get("title") or str(_cid), "ok": 0,
                                    "why": "пропущен: админ канала занят или недоступен"})
                continue
            try:
                _prep = await asyncio.wait_for(
                    _ovf.prepare_channel(dict(_adm), ch, _ch_setup), timeout=180)
            except Exception as _pe:
                _prep = {"ok": False, "error": str(_pe)[:80]}
            if not _prep.get("ok"):
                await _ovf.mark(pool, owner_id, _chain_key, f"id:{_cid}", _cid,
                                _ovf.ST_BURNED, reason=str(_prep.get("error") or ""),
                                op_id=op_id)
                _chan_trail.append({"ref": ch.get("title") or str(_cid), "ok": 0,
                                    "why": f"пропущен: {_prep.get('error')}"})
                continue
            group = _prep["ref"]
            _cur_chan_id = _cid
            _chan_switches += 1
            await _ovf.mark(pool, owner_id, _chain_key, group, _cid, _ovf.ST_ACTIVE,
                            prepared=True, op_id=op_id)
            _chan_trail.append({"ref": group, "ok": 0, "why": "",
                                "setup": ", ".join(_prep.get("done") or [])})
            # Промоутер нового канала — его админ (создатель резерва).
            _promoter = None
            _promoter_rest_until[0] = 0.0
            try:
                _st = await asyncio.wait_for(
                    inv.channel_admin_status(_adm["session_str"], dict(_adm), group),
                    timeout=45)
                if _st.get("can_promote"):
                    _promoter = _adm
                if int(_st.get("participants", -1)) >= 0:
                    _chan_members = int(_st["participants"])
                    _chan_members_at_ok = _chan_ok
            except Exception:
                log_exc_swallow(log, f"mass_invite op={op_id}: overflow admin probe")
            # Аккаунт, взятый в операцию ради нового канала, промоутить некого
            # без его user_id — дочитываем недостающие.
            _missing_uid = [int(x["id"]) for x in accounts if int(x["id"]) not in _acc_uid]
            if _missing_uid and _promoter is not None:
                for _r in (await _safe_fetch(
                        pool, "SELECT id, tg_user_id FROM tg_accounts "
                        "WHERE owner_id=$1 AND id=ANY($2::bigint[])",
                        owner_id, _missing_uid) or []):
                    if _r.get("tg_user_id"):
                        _acc_uid[int(_r["id"])] = _r["tg_user_id"]
            # В новом канале права выдаются заново: выбывшие только из-за прав
            # возвращаются в круг, счётчик попыток выдачи обнуляется.
            for _nr in list(_no_rights_ids):
                retired.discard(_nr)
            _no_rights_ids.clear()
            _no_rights_on_demand.clear()
            # Новый канал — счёт «не смогли добавить» начинается заново: прошлый
            # относился к покинутому каналу.
            _chan_no_rights_accs.clear()
            if _invite_link:
                try:
                    _invite_link = await asyncio.wait_for(
                        inv.export_group_invite_link(_adm["session_str"], dict(_adm), group),
                        timeout=45) or _invite_link
                except Exception:
                    log_exc_swallow(log, f"mass_invite op={op_id}: overflow link export")
            log.info("mass_invite op=%d: канал исчерпан (%s) — переходим в канал "
                     "резерва %s", op_id, reason[:100], group[:80])
            await _journal_write(
                pool, "INSERT INTO operation_log(op_id, step_num, target, status, message) "
                "VALUES($1,0,'overflow','ok',$2)", op_id,
                f"канал исчерпан ({reason[:120]}) → следующий канал резерва: {group[:120]}")
            return True
        return False

    _MEMBERS_RECHECK = 15   # перечитывать реальное число участников каждые N инвайтов

    async def _refresh_chan_members() -> None:
        """Перечитать РЕАЛЬНОЕ число участников текущего канала из Telegram.

        Нужно для честной ротации резерва: часть приглашённых могла выйти, и
        канал не «полон на 200 отправленных», а реально держит меньше — тогда
        дозабиваем. Читаем промоутером (он админ), иначе любым инвайтером с
        сессией. Не чаще чем раз в _MEMBERS_RECHECK инвайтов (см. вызывающий
        код), чтобы не дёргать Telegram на каждом шаге. Сбой — не блокирует.
        """
        nonlocal _chan_members, _chan_members_at_ok
        _probe = _promoter or next((a for a in accounts if a.get("session_str")), None)
        if not _probe or not _probe.get("session_str"):
            return
        try:
            _st = await asyncio.wait_for(
                inv.channel_admin_status(_probe["session_str"], dict(_probe), group),
                timeout=45)
            if _st.get("ok") and int(_st.get("participants", -1)) >= 0:
                _chan_members = int(_st["participants"])
                _chan_members_at_ok = _chan_ok
        except Exception:
            log_exc_swallow(log, f"mass_invite op={op_id}: refresh members")

    async def _leave_after_seat_release(acc_id: int) -> None:
        """Аккаунт, чья роль админа закончилась, выходит из чата САМ.

        Полный цикл ротации, который просил владелец: «вступил по ссылке →
        получил права → пригласил → вышел», а не «вступил и остался в чате
        навсегда, даже отработав своё». leave_channel коннектится под
        сессией САМОГО аккаунта (не промоутера) — для РАЗНЫХ аккаунтов это
        безопасно параллелить (в отличие от demote через одного промоутера,
        см. demote_from_admin_batch). Освобождает не только место админа
        (уже снято выше), но и след недавно промоутнутого-и-разжалованного
        аккаунта в списке участников. Best-effort: сбой выхода не должен
        ронять прогон — аккаунт просто останется участником чуть дольше."""
        _acc = _acc_by_id.get(acc_id)
        if not _acc or not _acc.get("session_str"):
            return
        try:
            await asyncio.wait_for(
                account_manager.leave_channel(_acc["session_str"], group, _acc=dict(_acc)),
                timeout=30)
        except Exception as _le:
            log.debug("mass_invite op=%d acc=%s: leave_channel after seat release failed: %s",
                      op_id, acc_id, _le)

    async def _release_admin_seat(acc_id: int) -> None:
        """Снять права админа с аккаунта, если он их держал, — освобождает
        место для следующего в очереди ротации (см. "admins_too_much" выше).

        Вызывается при КАЖДОМ выводе аккаунта из круга (retired.add): аккаунт,
        закончивший работу (батч/лимит/флуд/сбой), больше не нуждается в
        админке, и держать её впустую — и лишний след для детекта, и напрасно
        занятое место, если у чата их не хватает на весь флот. Best-effort:
        сбой демоута не должен ронять прогон — аккаунт просто останется
        админом чуть дольше."""
        nonlocal _admin_seats_freed
        if acc_id not in _admin_seats or _promoter is None:
            return
        _u = _acc_uid.get(acc_id)
        if not _u:
            _admin_seats.discard(acc_id)  # без user_id снять права нечем — просто забываем о месте
            await _leave_after_seat_release(acc_id)
            return
        try:
            ok = await asyncio.wait_for(
                account_manager.demote_from_admin(
                    _promoter["session_str"], group, int(_u), _acc=dict(_promoter)),
                timeout=30)
            if ok:
                _admin_seats_freed += 1
        except Exception as _de:
            log.debug("mass_invite op=%d acc=%s: demote_from_admin failed: %s",
                      op_id, acc_id, _de)
        _admin_seats.discard(acc_id)
        await _leave_after_seat_release(acc_id)

    async def _release_admin_seats_batch(acc_ids) -> None:
        """То же самое, но для ПАЧКИ аккаунтов сразу (ребаланс флота может
        разом вывести из круга десяток+) — ОДНИМ подключением промоутера, а
        не параллельными.

        Раньше здесь стоял asyncio.gather(*(_release_admin_seat(id) for id in
        acc_ids)) — параллельно, но КАЖДЫЙ demote_from_admin коннектится
        напрямую (без мьютекса сессии, см. docstring
        account_manager.demote_from_admin_batch), а ВСЕ они используют ОДНУ И
        ТУ ЖЕ сессию промоутера. N параллельных connect() на одном auth-key —
        AUTH_KEY_DUPLICATED, ровно то, от чего мьютекс в connect_client
        защищает везде в продукте. На живом прогоне это и дало «зависла на
        2/77»: гейт живого риск-пульса/ребаланса выше уводит счёт аккаунтов
        куда-то в сторону долгого выяснения отношений сессии с Telegram вместо
        быстрого освобождения места. demote_from_admin_batch коннектится ОДИН
        раз на весь пакет — ни гонки за сессию, ни лишних connect()."""
        nonlocal _admin_seats_freed
        ids = [int(a) for a in acc_ids if int(a) in _admin_seats]
        if not ids or _promoter is None:
            for a in acc_ids:
                _admin_seats.discard(int(a))
            return
        targets: dict[int, int] = {}  # acc_id -> tg_user_id
        for a in ids:
            _u = _acc_uid.get(a)
            if _u:
                targets[a] = int(_u)
        if targets:
            try:
                res = await asyncio.wait_for(
                    account_manager.demote_from_admin_batch(
                        _promoter["session_str"], group, list(targets.values()),
                        _acc=dict(_promoter)),
                    timeout=60)
                _admin_seats_freed += sum(1 for v in res.values() if v)
            except Exception as _de:
                log.debug("mass_invite op=%d: demote_from_admin_batch failed: %s", op_id, _de)
        for a in acc_ids:
            _admin_seats.discard(int(a))
        # Выход из чата — своей сессией у КАЖДОГО, поэтому, в отличие от
        # демоута через промоутера, здесь параллель безопасна: разные аккаунты
        # держат разные auth-key, гонки за одну сессию нет.
        if ids:
            await asyncio.gather(
                *(_leave_after_seat_release(a) for a in ids), return_exceptions=True)

    # ── Очередь-планировщик ──────────────────────────────────────────────────
    # Раньше аудитория НАРЕЗАЛАСЬ по аккаунтам заранее (_chunks). Цену платил
    # пользователь, причём дважды:
    #   • аккаунт словил флуд на середине своего куска — весь его хвост исчезал
    #     НАВСЕГДА, хотя рядом стояли свежие аккаунты;
    #   • аккаунт, чей кусок кончился или был срезан суточным лимитом, просто
    #     простаивал, пока другие догрызали свои куски.
    # Теперь цели лежат в ОДНОЙ общей очереди, аккаунты разбирают её по батчу за
    # круг, а неотработанный хвост возвращается в голову очереди. Побочный — и
    # для anti-detection не менее важный — эффект: круговая ротация вместо
    # «выжать один аккаунт досуха, потом взяться за следующий» размазывает
    # нагрузку по флоту, а не рисует всплеск на одном аккаунте.
    q_users: deque = deque(all_users)
    q_phones: deque = deque(all_phones)
    retired: set[int] = set()     # аккаунты, выбывшие из круга (флуд/лимит/сбой)
    _no_rights_ids: set[int] = set()  # выбыли только из-за прав — вернутся в новом канале
    _no_rights_retired = 0        # аккаунтов выведено из-за отсутствия прав админа
    # Чат получил ОГРАНИЧЕНИЕ Telegram (в него больше нельзя добавлять никого):
    # это видно не по одной цели, а по тому, что НЕСКОЛЬКО аккаунтов подряд не
    # смогли добавить НИКОГО в ЭТОТ канал — ни сами, ни после выдачи прав
    # промоутером. Копим ПО ТЕКУЩЕМУ каналу (сбрасывается в _switch_channel) и,
    # когда порог взят при нуле успехов, переливаемся в резерв тем же пивотом,
    # что и при заполнении. Отдельно от _no_rights_retired (тот — за весь прогон).
    _chan_no_rights_accs: set[int] = set()
    _chat_restricted_switched = False  # уже перелились из-за ограничения этого чата
    # Порог распознавания ограничения чата — из движка (единый источник).
    _CHAT_RESTRICTED_MIN_ACCS = inv.CHAT_RESTRICTED_MIN_ACCOUNTS
    budget: dict[int, int] = {}   # остаток инвайтов на аккаунт за прогон
    group_broken = False          # группа недоступна — гнать по ней флот бессмысленно
    _group_broken_reason = ""     # почему остановились по чату (safe-режим/недоступность)
    _trick_chat_full = False      # промоут-трюк упёрся в лимит участников канала

    # Безопасный режим: ДО массового притока оцениваем живость чата (участники +
    # свежесть переписки). «Холодный» приток в тихий/малолюдный чат мгновенно
    # ловит флуд, поэтому governor режет темп/останавливает по liveness. Best-
    # effort одним аккаунтом; сбой не рушит операцию (governor работает и без оценки).
    if _safe_mode and accounts:
        try:
            from services import smart_invite as _si
            _lv_acc = dict(accounts[0])
            _lv_client = await account_manager.connect_client(
                _lv_acc["session_str"], _lv_acc, "resolve")
            try:
                _lv_entity = await inv._resolve_group_entity(
                    _lv_client, group, acc_id=_lv_acc.get("id"))
                if group == _main_ref and inv._group_channel_id(_lv_entity):
                    _main_chan_id = int(inv._group_channel_id(_lv_entity))
                _lv_score = await _si.assess_and_store_liveness(
                    pool, owner_id, _group_key, _lv_client, _lv_entity)
                log.info("mass_invite op=%d: safe-режим liveness чата = %s", op_id, _lv_score)
            finally:
                try:
                    await _lv_client.disconnect()
                except Exception:
                    pass
        except Exception as _lv_exc:
            log.debug("mass_invite op=%d: liveness-оценка пропущена: %s", op_id, _lv_exc)
    _group_reason = ""            # ЧЕМ именно недоступна (нет прав/закрыта/лимит)
    _fail_reasons: dict[str, int] = {}  # причина отказа → счётчик (для честного итога)
    # Стоп-кран по флудам на ВЕСЬ флот: Telegram смотрит на аккаунты как на группу,
    # поэтому N подряд PeerFlood/FloodWait без единого успеха = флот перегрет,
    # продолжать значит жечь оставшиеся аккаунты в бан. Порог из env (0 = выкл).
    flood_storm = False
    flood_streak = 0
    invited_this_run: set = set()  # цели, реально отданные движку — для дедупа впредь
    # Цели, чья запись в дедуп ещё не подтверждена базой: переносятся в
    # следующую запись, пока не подтвердятся.
    _dedup_unconfirmed: set = set()

    async def _remember_invited(targets) -> None:
        """Записать обработанные цели в дедуп СРАЗУ, а не в конце прогона.

        `invited_this_run` копился в памяти процесса всю операцию — а это часы
        пейсинга против банов. Запись шла одним запросом в самом конце, поэтому
        любой обрыв до финала (рестарт воркера, потолок прогона, длинная
        флуд-пауза, отмена, падение контейнера) терял дедуп ЦЕЛИКОМ, и следующая
        попытка приглашала тех же людей второй раз. Для самой баноопасной
        операции продукта это худший возможный исход, и обещание «взятые цели
        сохранены — повтор продолжит с того же места» было неправдой.

        Журнал операции тут не помогает: он привязан к номеру операции, а дедуп
        инвайта живёт по (owner_id, group_key) и обязан работать для НОВОЙ
        операции-повтора.

        Запись идемпотентна (ON CONFLICT DO NOTHING), один запрос на пачку —
        пачки идут минутами друг от друга, так что цена незаметна.
        """
        _new = {str(t) for t in targets if t is not None} - invited_this_run
        invited_this_run.update(_new)
        # Неподтверждённые цели переносятся в СЛЕДУЮЩУЮ запись. Раньше неудачная
        # запись пачки просто терялась: внутри прогона это не видно (цели держит
        # набор в памяти), а следующий прогон приглашал тех же людей повторно —
        # и узнать об этом было негде. Запись идемпотентна, пачки идут минутами
        # друг от друга, так что повторная отправка той же пачки ничего не стоит.
        _dedup_unconfirmed.update(_new)
        if not _dedup_unconfirmed:
            return
        # Перелив по резерву: человек, приглашённый в канал цепочки, записан и
        # под ключом самой кампании (его видят все её каналы и продолжения), и
        # под ключом канала, куда реально пригласили, — чтобы и отдельная
        # кампания прямо в этот канал его не позвала второй раз.
        _extra = _alias_keys()
        if _extra:
            from services import invite_dedup as _idd
            await _idd.remember(pool, owner_id, _extra, _new, op_id=op_id)
        if await _record_invited_targets(
                pool, owner_id, _group_key, op_id, _dedup_unconfirmed):
            _dedup_unconfirmed.clear()

    async def _premark_batch(targets) -> None:
        """Предзапись пачки перед сетью — см. `_premark_invite_targets`."""
        if not _skip_invited:
            return
        await _premark_invite_targets(pool, owner_id, _group_key, op_id, targets)

    async def _unmark_untried(batch, settled) -> None:
        """Снять предзапись с нерассмотренных — см. `_unmark_untried_invites`."""
        if not _skip_invited:
            return
        await _unmark_untried_invites(pool, owner_id, _group_key, op_id, batch, settled,
                                      keep=invited_this_run)

    _phones_not_found = 0          # номеров не в Telegram (для честного отчёта)
    _ok_logged = 0                 # сколько успешных целей записано в лог (для CSV)
    _ok_seen: set = set()          # уже залогированные 'ok' цели (без дублей в отчёте)
    _OK_LOG_CAP = 20000            # потолок per-target 'ok' строк, чтобы не пух лог
    import os as _os_env
    try:
        _flood_stop_streak = max(0, int(_os_env.getenv("INVITE_FLOOD_STOP_STREAK", "5")))
    except (TypeError, ValueError):
        _flood_stop_streak = 5
    # Окно шторма. Прежний счётчик считал не «флуды подряд по времени», а
    # «батчи с флудом, между которыми не было НИ ОДНОГО успешного батча», и
    # сбрасывался только при ok>0. К концу прогона в очереди остаются в основном
    # цели с закрытой приватностью: батч честно отдаёт ok=0, серию не сбрасывает,
    # и пять флудов, разбросанных по двум часам, складывались в «шторм»,
    # которого нет. Так остановился прогон, где на 380 целей было 6 флудов (1,6%)
    # и 203 успеха — причём в режиме «один проход», где стоп-кран и есть
    # единственная защита вместо суточного лимита.
    #
    # Настоящий шторм — это КУЧНОСТЬ: Telegram смотрит на флот как на группу и
    # бьёт по нему в короткий промежуток. Поэтому считаем флуды в скользящем
    # окне времени.
    try:
        _flood_window_sec = max(60, int(_os_env.getenv("INVITE_FLOOD_WINDOW_SEC", "600")))
    except (TypeError, ValueError):
        _flood_window_sec = 600
    _flood_times: list = []        # отметки времени флудов (монотонные часы)
    # ДЛИННЫЙ FloodWait (≥ порога) — это НЕ «притормози», а «аккаунт достиг
    # жёсткого потолка приглашений и забанен на приглашения на ~сутки». Считать
    # его наравне с 60-секундным (обычный стоп-кран) — значит позволить флоту
    # выжечь себя в суточные баны по одному (реальный лог: 7 аккаунтов по 86400с,
    # а операция всё шла). Поэтому длинные флуды считаем ОТДЕЛЬНО и стопаем раньше:
    # несколько суточных банов = весь флот у потолка по этому чату/паттерну.
    try:
        _long_flood_s = max(300, int(_os_env.getenv("INVITE_LONG_FLOOD_SEC", "3600")))
    except (TypeError, ValueError):
        _long_flood_s = 3600
    try:
        _long_flood_stop = max(0, int(_os_env.getenv("INVITE_LONG_FLOOD_STOP", "3")))
    except (TypeError, ValueError):
        _long_flood_stop = 3
    _long_floods = 0               # сколько аккаунтов получили ДЛИННЫЙ (суточный) флуд
    # Сколько аккаунтов флота инвайтят ОДНОВРЕМЕННО. Раньше круг обрабатывал
    # аккаунты строго по одному (`for acc in active` с await на каждый батч):
    # флот из 20 слал батчи по очереди, пользователь видел «работает один
    # аккаунт», а при короткой аудитории до дальних аккаунтов очередь не
    # доходила вовсе. Теперь батчи круга уходят в сеть параллельно, чанками по
    # _parallel; учёт (счётчики/флуд/дедуп/права/лог) остаётся ПОСЛЕДОВАТЕЛЬНЫМ.
    # Разные аккаунты — разные сессии/прокси, для Telegram это независимые
    # клиенты; параллельность НЕ ускоряет отдельный аккаунт, лишь убирает
    # простой флота. INVITE_PARALLEL=1 возвращает прежнее строго последовательное
    # поведение (аварийный откат без передеплоя).
    try:
        _parallel = max(1, int(_os_env.getenv("INVITE_PARALLEL", "4")))
    except (TypeError, ValueError):
        _parallel = 4

    _dedup_live = 0   # отсеяно прямо перед отправкой: их успела пригласить другая операция

    def _invited_keys_now() -> set:
        """Кого уже звали в этот канал: журнал на старте плюс этот прогон."""
        return set(_already) | {_coo.compare_key(t) for t in invited_this_run}

    def _alias_keys() -> list:
        """Другие ключи канала, куда сейчас приглашаем (id, ссылка канала резерва)."""
        from services import invite_dedup as _idd
        _cid = _main_chan_id if group == _main_ref else _cur_chan_id
        return [k for k in _idd.dedup_keys(group, _cid) if k != _group_key]

    async def _drop_invited_meanwhile(batch: list) -> list:
        """Отсеять из батча тех, кого пригласили ПОСЛЕ старта этого прогона.

        Дедуп читается один раз на старте, а прогон идёт часами. Параллельная
        операция в тот же канал (продолжение и ручной перезапуск, две вкладки)
        за это время приглашает людей из той же аудитории, и без сверки перед
        отправкой они получали второе приглашение. Сверяем по журналу дедупа
        одним запросом на батч. Сбой — отправляем как есть (как и на старте).
        """
        nonlocal _dedup_live
        if not _skip_invited or not batch:
            return batch
        _vals = sorted({str(b) for b in batch} | {_coo.compare_key(b) for b in batch})
        try:
            # Под всеми ключами канала: приглашённого из бота (тот пишет по id)
            # или прямо в канал резерва видно и здесь.
            rows = await pool.fetch(
                "SELECT target FROM invite_target_log "
                "WHERE owner_id=$1 AND group_key = ANY($2::text[]) AND target = ANY($3::text[])",
                owner_id, [_group_key] + _alias_keys(), _vals)
        except Exception:
            return batch
        _taken = {_coo.compare_key(r["target"]) for r in (rows or [])}
        if not _taken:
            return batch
        _keep = [b for b in batch if _coo.compare_key(b) not in _taken]
        _dedup_live += len(batch) - len(_keep)
        return _keep

    def _take(q: deque, n: int) -> list:
        out: list = []
        while q and len(out) < n:
            out.append(q.popleft())
        return out

    async def _give_back(q: deque, items: list) -> None:
        """Вернуть неотработанное в ГОЛОВУ очереди — порядок аудитории сохраняется.

        И снять с него предзапись: вернулось в очередь — значит не приглашено, а
        помеченная цель больше не попадёт ни в один батч (её отсеет сверка перед
        отправкой). Инвариант держится здесь, а не в семи местах возврата.
        """
        for it in reversed(items):
            q.appendleft(it)
        await _unmark_untried(items, [])

    async def _acc_budget(acc) -> int:
        """Сколько инвайтов аккаунт вправе сделать за прогон (0 = выбыл).

        Берём СТРОЖАЙШИЙ из ограничений: заданного пользователем и лимита режима
        объёма (рекомендованного по истории / прогрессивного / потолка «одного
        прохода»). Уже
        израсходованное за сегодня вычитается везде, поэтому повторный запуск
        не удваивает суточный объём.
        """
        _cap = await _acc_mode_cap(acc)
        # Ручной лимит на аккаунт — потолок в ЛЮБОМ режиме. Раньше «прогрессивно»
        # его не читал вовсе: «по 5 с аккаунта» превращалось в 25–50.
        if _per_acc_limit:
            _cap = min(_cap, _per_acc_limit)
        # Общий бюджет account_budget инвайт не режет: у инвайта свой умный
        # суточный лимит выше (см. account_budget._OWN_LIMIT_ACTIONS).
        return max(0, int(_cap))

    async def _acc_mode_cap(acc) -> int:
        """Лимит режима объёма с вычетом сделанного сегодня (без ручного лимита)."""
        _queue_cap = len(all_users) + len(all_phones)
        # Режим «прогрессивно»: лимит на аккаунт по его возрасту/доверию (свежим
        # мало, отстоявшимся больше). Живые сигналы флуда всё так же тормозят.
        if _volume_mode == "progressive":
            try:
                from services.flood_engine import progressive_daily_cap
                _pg = await progressive_daily_cap(pool, int(acc["id"]))
                return max(0, int(_pg.get("remaining") or 0))
            except Exception:
                log.debug("mass_invite: progressive cap unavailable acc=%s", acc.get("id"))
                return 5
        # Режим «один проход»: не клампим к предсказанному суточному лимиту —
        # берём потолок ёмкости. Реальную безопасность держат сигналы флуда +
        # стоп-кран флота, а не гадание. Но потолок СУТОЧНЫЙ: сделанное сегодня
        # вычитается, иначе каждый перезапуск давал ещё один полный потолок.
        if _one_pass:
            from services.flood_engine import _INVITE_LIMIT_CEILING as _ceil
            from services.flood_engine import progressive_daily_cap
            try:
                _used = int((await progressive_daily_cap(pool, int(acc["id"])))
                            .get("used_today") or 0)
            except Exception:
                _used = 0
            return max(0, _ceil - _used)
        try:
            from services.flood_engine import recommended_daily_limit
            _rec = await recommended_daily_limit(pool, int(acc["id"]))
        except Exception:
            log.debug("mass_invite: daily limit unavailable acc=%s", acc.get("id"))
            _rec = None
        if _rec is None:
            # Ни рекомендации — потолком служит сама очередь (ручной лимит,
            # если задан, наложит _acc_budget).
            return _queue_cap
        _remaining = int(_rec.get("remaining") or 0)
        if _remaining <= 0:
            log.info(
                "mass_invite op=%d acc=%s: суточный лимит исчерпан (%s/%s, %s)",
                op_id, acc.get("id"), _rec.get("used_today"), _rec.get("limit"),
                _rec.get("basis"),
            )
        return _remaining

    # Метод «ссылка в ЛС» И финальный фолбэк («никаким другим способом не
    # получилось») используют ОДНУ ссылку — экспортируем один раз (первым
    # аккаунтом, у которого получилось), а не заново для каждой цели/аккаунта.
    _invite_link = ""
    if _invite_method == "link" or _link_fallback:
        from services import mass_inviter_engine as _lnk
        for a in accounts:
            try:
                _invite_link = await asyncio.wait_for(
                    _lnk.export_group_invite_link(a["session_str"], dict(a), group),
                    timeout=45)
            except Exception:
                _invite_link = ""
            if _invite_link:
                break
        if not _invite_link:
            if _invite_method == "link":
                return {"status": "failed",
                        "summary": "⚠️ Не удалось получить ссылку-приглашение группы. "
                        "Нужен аккаунт с правом «Пригласительные ссылки» (админ/создатель) "
                        "или откройте у группы публичную ссылку."}
            # Фолбэк — не основной метод: без ссылки просто нечем его выполнить,
            # но это НЕ повод рушить весь прогон (остальные методы работают как
            # обычно). Тихо выключаем только этот последний шаг.
            _link_fallback = False

    if _main_needs_switch:
        # Главный канал этой цепочки уже заполнен (или закрыт) прошлым прогоном:
        # сразу берём следующий канал резерва, а не стучимся в полный.
        if not await _switch_channel("заполнен в прошлом прогоне",
                                     _main_prev_status or _ovf.ST_FULL):
            return {"status": "failed",
                    "summary": ("⚠️ Главный канал этой кампании уже заполнен, а в резерве "
                                "нет пустых каналов. Добавьте в резерв новые каналы "
                                "и запустите снова.")}

    step = 0
    _given_back_n = 0
    _last_rebalance = time.monotonic()
    # Карантин (is_account_quarantined) проверяется здесь ЖИВЫМ пульсом, а не
    # только один раз на старте (_filter_quarantined_accounts выше). Прогон может
    # идти часами (паузы до 900с на флуде, ребаланс каждые 20с) — аккаунт, ушедший
    # в карантин ПОСЛЕ старта (например, поймал critical-ограничение в ДРУГОЙ
    # операции — тот же реальный Telegram-аккаунт), иначе продолжал бы приглашать
    # до конца прогона. Реже ребаланса: запрос идёт по КАЖДОМУ аккаунту флота, а не
    # COUNT(*), 20с для полусотни аккаунтов — заметная лишняя нагрузка на БД.
    _last_quarantine_check = time.monotonic()
    _REQUARANTINE_EVERY_S = 300.0

    # Ограничитель одновременных инвайтов флота. Разные аккаунты бьют по сети
    # независимо; семафор держит не больше _parallel одновременно, чтобы не
    # открыть разом сотню соединений и не залить чат всем флотом в одну секунду.
    _invite_sem = asyncio.Semaphore(_parallel)

    async def _fire(acc, batch, by_phone):
        """Разослать ОДИН батч одним аккаунтом (сеть). Исключение не роняет круг:
        возвращаем его как результат — решение «ретайрить ли аккаунт» на уровне
        обработки (Фаза C), как было в прежнем try/except вокруг батча."""
        async with _invite_sem:
            try:
                if by_phone:
                    # Телефоны идут импортом контакта: промоут-трюк требует уже
                    # резолвнутой сущности, поэтому номера всегда обычным путём.
                    # Уже приглашённые по @username/id — номер их не позовёт.
                    return await inv.invite_by_phones(
                        acc["session_str"], dict(acc), group, batch,
                        skip_keys=_invited_keys_now() if _skip_invited else None,
                        on_attempt=_premark_batch)
                if _invite_method == "admin":
                    # «Через админку»: цель промоутится в админы (добавляется в
                    # чат) → права тут же снимаются → остаётся участником.
                    return await inv.add_via_promote(
                        acc["session_str"], dict(acc), group, batch,
                        on_attempt=_premark_batch)
                if _invite_method == "link":
                    # «Ссылка в ЛС»: рассылаем цель ссылку-приглашение.
                    return await inv.invite_via_link_batch(
                        acc["session_str"], dict(acc), _invite_link, batch,
                        _link_msg, _pace_mult, on_attempt=_premark_batch)
                # Множитель темпа уходит ВНУТРЬ батча (см. invite_batch).
                # Метка ДО самой отправки, по цели: обрыв процесса между
                # приглашением и записью иначе зовёт человека второй раз
                # (см. _premark_invite_targets).
                return await inv.invite_batch(
                    acc["session_str"], dict(acc), group, batch, _pace_mult,
                    # Выключатель канарейки — на каждом батче, а не только на
                    # старте: откат доходит до идущей операции за полминуты.
                    bulk=(_bulk_api and not await _rollout.bulk_killed(pool)),
                    on_attempt=_premark_batch)
            except Exception as exc:  # не BaseException: отмену операции пропускаем наверх
                return exc

    async def _iter_round(active):
        """Один круг флота. Набираем батчи чанками по _parallel и рассылаем чанк
        ПАРАЛЛЕЛЬНО, отдавая результаты вызывающему по одному. Набор целей,
        суточные лимиты, governor чата (safe-режим) — ровно как раньше; ново лишь
        то, что сеть нескольких аккаунтов идёт одновременно, а не по очереди.

        Между чанками сверяем стоп-флаги (шторм флудов / закрытая группа /
        отмена / лимит), чтобы флот останавливался так же рано, как в
        последовательном режиме — не «уже разослали всем, потом заметили»."""
        nonlocal group_broken, _group_broken_reason
        _ai = 0
        while _ai < len(active):
            if group_broken or flood_storm:
                return
            if await _is_cancelled(pool, op_id):
                return
            if _max_invites and step >= _max_invites:
                return

            # ── Фаза A: набрать чанк до _parallel батчей (без тяжёлой сети) ──
            _chunk: list = []
            _chunk_planned = 0
            while _ai < len(active) and len(_chunk) < _parallel:
                acc = active[_ai]
                _ai += 1
                if not q_users and not q_phones:
                    break
                acc_id = int(acc["id"])
                if acc_id not in budget:
                    budget[acc_id] = await _acc_budget(acc)
                cap = budget[acc_id]
                if cap <= 0:
                    retired.add(acc_id)
                    await _release_admin_seat(acc_id)
                    # Выбыл по суточному лимиту, ни разу не сработав → «не
                    # задействовали» именно из-за лимита (для честного итога).
                    if acc_id not in _used_accounts:
                        _daily_capped.add(acc_id)
                    continue

                take_n = min(batch_size, cap)
                if _max_invites:
                    take_n = min(take_n, _max_invites - step - _chunk_planned)
                if _per_channel_limit:
                    # Лимит участников на канал: не набирать сверх остатка ДО
                    # реального числа подписчиков (а не до числа отправленных
                    # инвайтов — вышедшие освобождают места, их дозабиваем).
                    # Пока реальное число не прочитано (_chan_members < 0) —
                    # оцениваем по отправленным, как раньше.
                    _fill_now = _chan_members if _chan_members >= 0 else _chan_ok
                    take_n = min(take_n, _per_channel_limit - _fill_now - _chunk_planned)
                if take_n <= 0:
                    break

                # Сначала опустошаем очередь user_refs, потом телефоны: телефоны
                # дороже (импорт контакта) и оставлять их на конец безопаснее.
                by_phone = not q_users
                queue = q_phones if by_phone else q_users
                batch = await _drop_invited_meanwhile(_take(queue, take_n))
                if not batch:
                    continue

                # Безопасный режим: governor уровня ЧАТА решает, можно ли слать.
                # abort — чат «мёртвый»/убивает приглашённых, стоп всей операции.
                # Иначе — ждём окно частоты/паузу чата и возвращаем batch (цели
                # не тратим на отказ).
                if _safe_mode:
                    from services import smart_invite as _si
                    _dec = await _si.can_invite(pool, owner_id, _group_key)
                    if not _dec.allowed:
                        await _give_back(queue, batch)
                        if _dec.abort:
                            # Ключ governor'а — от МАТЕРИ (см. _group_key): после
                            # ротации у новой дочерней истории нет, проверка увидит
                            # «нет данных» и поведёт себя ОСТОРОЖНЕЕ, а не рискованнее.
                            if await _rotate_daughter(_dec.reason):
                                continue
                            if await _switch_channel(_dec.reason, _ovf.ST_BURNED):
                                continue
                            group_broken = True
                            _group_broken_reason = _dec.reason
                            log.warning("mass_invite op=%d: safe-режим СТОП по чату: %s",
                                        op_id, _dec.reason)
                            break  # уже набранный чанк дошлём, дальше круг остановится
                        _wait = max(1.0, min(float(_dec.wait_sec), 120.0))
                        log.info("mass_invite op=%d: safe-режим пауза чата %.0fс: %s",
                                 op_id, _wait, _dec.reason)
                        await _pause_watching_for_cancel(
                            pool, op_id, _wait, "mass_invite_chat_window")
                        # Раньше срока из этой паузы выходят ТОЛЬКО по отмене — и
                        # тогда круг обязан закончиться здесь же. Просто пропустить
                        # паузу нельзя: её назначил governor чата (окно частоты), и
                        # уже набранный чанк ушёл бы в рассылку раньше, чем чат
                        # готов принимать — это новый флуд, а не экономия времени.
                        if await _is_cancelled(pool, op_id):
                            return
                        continue

                _chunk.append((acc, acc_id, cap, batch, queue, by_phone))
                _chunk_planned += len(batch)

            if not _chunk:
                # Ничего не набрали (все выбыли/на паузе/лимит) — не крутим пусто.
                if _ai >= len(active) or not (q_users or q_phones):
                    return
                continue

            # ── Фаза B: разослать чанк ПАРАЛЛЕЛЬНО ──
            # Канал, в который ушёл чанк: пока досчитываются его результаты,
            # group может смениться (ротация/резерв) — ошибка старого канала
            # не должна закрывать новый.
            _sent_group = group
            _results = await asyncio.gather(*[
                _fire(acc, batch, by_phone)
                for (acc, acc_id, cap, batch, queue, by_phone) in _chunk])

            # ── Фаза C у вызывающего: отдаём результаты по одному ──
            for (acc, acc_id, cap, batch, queue, by_phone), res in zip(_chunk, _results):
                yield acc, acc_id, cap, batch, queue, by_phone, res, _sent_group

    while (q_users or q_phones) and not group_broken and not flood_storm:
        if await _is_cancelled(pool, op_id):
            break
        if _max_invites and step >= _max_invites:
            log.info("mass_invite op=%d: достигнут лимит за прогон (%d)", op_id, _max_invites)
            break

        # Честный дележ на лету: другая операция владельца могла стартовать
        # ПОСЛЕ того, как эта захватила весь свободный флот — отдаём лишнее,
        # чтобы обе шли постепенно-параллельно, а не по очереди «до конца».
        if time.monotonic() - _last_rebalance >= _REBALANCE_EVERY_S:
            _last_rebalance = time.monotonic()
            _before_ids = {int(x["id"]) for x in accounts}
            _before_n = len(accounts)
            accounts = await _rebalance_claim(op_id, owner_id, accounts)
            if len(accounts) < _before_n:
                _given_back_n += _before_n - len(accounts)

            # Живой риск-пульс: не реже раза в _REQUARANTINE_EVERY_S — аккаунт,
            # ушедший в карантин ПОСЛЕ старта прогона, не должен приглашать до
            # самого конца (см. комментарий у _REQUARANTINE_EVERY_S выше).
            # include_risky — владелец ОСОЗНАННО оставил рисковых в круге; повторная
            # проверка не должна тайком выкидывать их же через несколько минут.
            if not _include_risky and time.monotonic() - _last_quarantine_check >= _REQUARANTINE_EVERY_S:
                _last_quarantine_check = time.monotonic()
                accounts, _fresh_q = await _filter_quarantined_accounts(pool, op_id, accounts)
                _quarantined_n += _fresh_q

            _kept_ids = {int(x["id"]) for x in accounts}
            _left_ids = _before_ids - _kept_ids
            if _left_ids:
                # Отданный другой операции или свежекарантинный аккаунт больше
                # НИКОГДА не выведется из круга обычным путём этого прогона (он
                # просто исчез из accounts) — без явного освобождения держал бы
                # место админа впустую до конца прогона, хотя реально им уже не
                # пользуется.
                #
                # ОДНИМ ПАКЕТОМ (_release_admin_seats_batch), НЕ по одному и НЕ
                # параллельно: это идёт каждые 20с прямо внутри главного цикла
                # инвайта. Последовательно по одному — при честном дележе с
                # другой операцией владельца ЗА РАЗ может уйти десяток+
                # аккаунтов, и потолок 30с на каждый превращается в 5+ минут
                # простоя (жалоба с живого прогона: «зависла на 2/77»).
                # Параллельно (было пробовано здесь же) — того хуже: ВСЕ
                # demote идут через сессию ОДНОГО промоутера, и N параллельных
                # connect() на одном auth-key — AUTH_KEY_DUPLICATED. Пакетный
                # вызов коннектится один раз на всех — быстро и безопасно.
                await _release_admin_seats_batch(_left_ids)
                retired = {a for a in retired if a in _kept_ids}
                budget = {k: v for k, v in budget.items() if k in _kept_ids}

        active = [a for a in accounts if int(a["id"]) not in retired]
        if not active:
            log.info(
                "mass_invite op=%d: свободных аккаунтов не осталось, в очереди %d целей",
                op_id, len(q_users) + len(q_phones),
            )
            break

        progressed = False
        # Круг флота: _iter_round набирает батчи чанками по _parallel и рассылает
        # их ПАРАЛЛЕЛЬНО, отдавая результаты по одному. Вся обработка результата
        # ниже — последовательная (без гонок по общему состоянию).
        async for acc, acc_id, cap, batch, queue, by_phone, res, sent_group in _iter_round(active):
            progressed = True
            if isinstance(res, Exception):
                # Батч не отработан вовсе — цели возвращаем в очередь (их подберёт
                # другой аккаунт), а этот выводим из круга, чтобы не зациклиться.
                log.warning("mass_invite op=%d acc=%s batch error: %s", op_id, acc.get("id"), res)
                await _give_back(queue, batch)
                retired.add(acc_id)
                await _release_admin_seat(acc_id)
                _noconnect_errs.append(str(res)[:160])
                continue

            # Нет прав админа у ЭТОГО аккаунта — проблема аккаунта, НЕ группы/целей.
            # Правильное поведение: аккаунт С правами (промоутер) ВЫДАЁТ права
            # безправному, чтобы работал весь флот, а не только создатель. При
            # первом no_rights пробуем на лету: инвайтер join'ит чат, промоутер
            # выдаёт ему invite_users — и аккаунт остаётся в круге (в следующем
            # круге он уже с правами). Только если промоутера нет ИЛИ выдача уже
            # была и не помогла — выводим из круга (анти-цикл), не роняя прогон.
            if res.get("no_rights"):
                await _give_back(queue, batch)  # цели вернуть — их возьмёт кто-то с правами
                _tries = int(_no_rights_on_demand.get(acc_id, 0))
                _reason = "no_promoter"
                # Внешний гейт обязан пропускать до САМОГО щедрого бюджета (30,
                # admins_too_much) — иначе аккаунт, реально ждущий ротации места,
                # обрывался бы после 3-й попытки, так и не дождавшись своей
                # очереди: причина текущей попытки известна только ПОСЛЕ звонка
                # в Telegram, а не до него. За точный бюджет для КАЖДОЙ причины
                # отвечает _retry_ok ниже, уже по факту свежего отказа.
                if _promoter is not None and _irec_promote_retry_allowed(
                        _tries, _MAX_ADMIN_SEAT_WAIT_ATTEMPTS):
                    _no_rights_on_demand[acc_id] = _no_rights_on_demand.get(acc_id, 0) + 1
                    try:
                        from services import account_manager as _am
                        _u = _acc_uid.get(acc_id)
                        if not _u:
                            _u = await asyncio.wait_for(
                                _am.resolve_self_user_id(acc["session_str"], dict(acc)), timeout=30)
                            if _u:
                                _acc_uid[acc_id] = int(_u)
                        if _promoter_resting():
                            # Промоутер под паузой Telegram (флуд в этом прогоне
                            # или пауза на выдаче прав). Стучаться к нему снова —
                            # эскалация на самом ценном аккаунте инвайта. Отказ
                            # временный: попытка засчитана, аккаунт ждёт в круге.
                            _reason = "flood"
                        elif _u:
                            # Инвайтер должен быть участником, затем выдаём права.
                            # Сбой вступления НЕ глушим молча: именно он приводит к
                            # not_participant на следующем шаге, и знать об этом надо.
                            try:
                                await asyncio.wait_for(
                                    _am.join_channel(acc["session_str"], group, _acc=dict(acc)),
                                    timeout=45)
                                # Анти-бан: просмотры на постах сразу после вступления.
                                await _view_after_join(acc)
                            except Exception as _je:
                                log.info("mass_invite op=%d acc=%s: вступление не удалось "
                                         "(%s) — права всё равно пробуем выдать",
                                         op_id, acc.get("id"), str(_je)[:80])
                            # Telegram регистрирует членство не мгновенно: со второй
                            # попытки даём ему секунду-другую, иначе снова получим
                            # not_participant и потеряем рабочий аккаунт.
                            if _tries:
                                await asyncio.sleep(min(5, 2 * _tries))
                            _okp, _reason = await asyncio.wait_for(
                                _am.promote_to_admin_ex(
                                    _promoter["session_str"], group, int(_u),
                                    _acc=dict(_promoter), invite_users=True, post_messages=False,
                                    add_admins=(_invite_method == "admin"),
                                    anonymous=True, pool=pool),
                                timeout=_PROMOTE_CALL_TIMEOUT_S)
                            if _reason == "flood":
                                _promoter_flooded()
                            if _okp:
                                _promoted_n += 1
                                _admin_seats.add(acc_id)
                                log.info("mass_invite op=%d acc=%s: права выданы на лету — "
                                         "остаётся в круге", op_id, acc.get("id"))
                                # Тот же джиттер, что и у промоутера в bulk-выдаче
                                # выше (1.5-3.0с): без паузы ПРОМОУТЕР делает
                                # EditAdminRequest подряд по разным целям каждый
                                # раз, когда кому-то не хватило прав, — машинный
                                # темп на ОДНОМ аккаунте, а не только на инвайтере.
                                await asyncio.sleep(random.uniform(1.5, 3.0))
                                continue  # НЕ ретайрим — попробует снова уже с правами
                        else:
                            _reason = "no_uid"
                    except Exception as _e:
                        _reason = "error"
                        log.debug("mass_invite op=%d acc=%s: on-demand promote failed: %s",
                                  op_id, acc.get("id"), _e)

                    # Временный отказ — аккаунт остаётся в круге и попробует в
                    # следующем круге, пока не исчерпает попытки. Окончательный
                    # (у промоутера нет права add_admins) повторять бессмысленно:
                    # тратить на него попытки — терять аккаунт медленнее, но так же.
                    #
                    # admins_too_much — отдельный, более терпеливый бюджет попыток:
                    # это не сетевая заминка, а ожидание своей очереди на РОТАЦИЮ
                    # места (см. _release_admin_seat) — она освобождается не по
                    # таймеру, а когда ДРУГОЙ аккаунт отработает свой батч и
                    # выбудет из круга, а это может занять много раундов.
                    _tries_now = _no_rights_on_demand[acc_id]
                    _retry_ok = (
                        _irec_promote_retry_allowed(_tries_now)
                        if _reason in ("not_participant", "flood", "error")
                        else _irec_promote_retry_allowed(_tries_now, _MAX_ADMIN_SEAT_WAIT_ATTEMPTS)
                        if _reason == "admins_too_much"
                        else False
                    )
                    if _retry_ok:
                        log.info("mass_invite op=%d acc=%s: выдача прав не прошла (%s), "
                                 "попытка %d — аккаунт остаётся в круге",
                                 op_id, acc.get("id"), _reason, _tries_now)
                        continue

                # Промоутера нет / попытки исчерпаны / отказ окончательный
                retired.add(acc_id)
                _no_rights_ids.add(acc_id)
                await _release_admin_seat(acc_id)
                _no_rights_retired += 1
                log.info("mass_invite op=%d acc=%s: нет прав админа, выдать не удалось (%s) — "
                         "выведен из круга, продолжаем аккаунтами с правами",
                         op_id, acc.get("id"), _reason)
                # Ограничение САМОГО чата: несколько аккаунтов не смогли добавить
                # НИКОГО в этот канал (ни сами, ни после выдачи прав), а успехов в
                # нём нет вовсе. Это не вина отдельного аккаунта — в чат больше
                # нельзя приглашать. Переливаемся в резерв тем же пивотом, что и при
                # заполнении: резерв оформляется тем же сетапом (такой же пост),
                # его админ становится промоутером, прогон продолжается.
                _chan_no_rights_accs.add(acc_id)
                if (not _chat_restricted_switched and inv.chat_looks_restricted(
                        len(_chan_no_rights_accs), _CHAT_RESTRICTED_MIN_ACCS)):
                    _why = (f"чат ограничен: {len(_chan_no_rights_accs)} аккаунтов подряд "
                            f"не смогли добавить никого")
                    if await _switch_channel(_why, _ovf.ST_BURNED):
                        _chan_no_rights_accs.clear()
                        log.warning("mass_invite op=%d: %s — перешли в резервный канал",
                                    op_id, _why)
                    else:
                        # Резерва нет/переливание выключено — честно сообщаем, что
                        # чат ограничен и нужен резервный канал, и останавливаемся,
                        # чтобы не выжигать остаток флота о заблокированный чат.
                        _chat_restricted_switched = True
                        if not _use_overflow:
                            group_broken = True
                            # _group_reason — то, что видит владелец в итоге
                            # («🚫 Не удалось добавлять в чат… Причина: …»).
                            _group_reason = (
                                "чат ограничен Telegram — в него больше нельзя "
                                "добавлять участников; задайте резервные каналы "
                                "(перелив), чтобы продолжить автоматически")
                            _group_broken_reason = _group_reason
                            log.warning("mass_invite op=%d: чат ограничен, резерва нет — "
                                        "остановка (нужны резервные каналы)", op_id)
                continue

            ok_n = int(res.get("ok") or 0)
            fail_n = int(res.get("failed") or 0)
            _already_in_total += int(res.get("already_in") or 0)
            # Движок обрывает батч на флуде/закрытой группе — хвост НЕ пробовали.
            # Кого именно не пробовали, движок говорит поимённо (untried): цель,
            # на которой пришёл флуд, Telegram не добавлял и не отклонял. Раньше
            # её считали «попробованной» по срезу ok+failed — она уходила в дедуп
            # как обработанная и больше не приглашалась никогда, а пакетный флуд
            # так терял весь батч.
            _admins_left.extend(res.get("admins_left") or [])
            _untried = res.get("untried")
            if _untried is not None:
                _ut_keys = {str(x) for x in _untried}
                tried = [b for b in batch if str(b) not in _ut_keys]
                leftover = [b for b in batch if str(b) in _ut_keys]
            else:
                _att = max(0, min(len(batch), ok_n + fail_n))
                tried, leftover = batch[:_att], batch[_att:]
            attempted = len(tried)
            # Короткие паузы Telegram движок пережил на месте — но пульс аккаунта
            # должен о них знать, иначе адаптивный темп на них не учится, а
            # соседние операции берут аккаунт как спокойный.
            await _note_short_floods(acc_id, res.get("short_floods"))
            # Решённые цели — те, по которым Telegram ответил поимённо. Их
            # метка остаётся, с остальных её снимает _unmark_untried ниже.
            if by_phone:
                _settled = (list(res.get("invited_phones") or [])
                            + list(res.get("invited_aliases") or [])
                            + list(res.get("already_phones") or []))
            elif ("added" in res) or ("dead" in res):
                _settled = list(res.get("added") or []) + list(res.get("dead") or [])
            else:
                _settled = list(tried) if attempted else []
            if attempted:
                if by_phone:
                    # Дедупим только УСПЕШНО приглашённые номера; «не в Telegram»
                    # не помечаем — их можно пробовать позже.
                    # Человек записан под всеми адресами: номером, @username и
                    # id — иначе он же из очереди по @username (или следующая
                    # кампания) получил бы второе приглашение.
                    await _remember_invited(_settled)
                    _deduped += len(res.get("already_phones") or [])
                    _phones_not_found += len(res.get("not_found_phones") or [])
                else:
                    # Дедупим ТОЛЬКО реально решённых: добавлен/уже в чате (added)
                    # и перманентно мёртвый username (dead). Временные сбои (флуд,
                    # таймаут, «прочее») и приватность в `tried` в журнал НЕ пишем —
                    # иначе человек, на котором один раз моргнула сеть, больше
                    # никогда не приглашался (жалоба владельца). Приватные уйдут в
                    # промоут-трюк (там дедупятся по факту добавления), остальное
                    # вернётся следующим прогоном. Фолбэк для старого контракта
                    # движка (нет added/dead) — прежнее поведение по `tried`.
                    await _remember_invited(_settled)
            # Снимаем ВСЕГДА, в том числе когда не попробовали ни одной цели:
            # иначе флуд на первой стоил бы всей пачке больше ни одного захода.
            await _unmark_untried(batch, _settled)
            total_ok += ok_n
            total_fail += fail_n
            _chan_ok += ok_n
            _chan_trail[-1]["ok"] += ok_n
            # Успех в канале обнуляет счётчик «подряд не смогли добавить»: значит
            # чат принимает приглашения, и накопленные no_rights были про аккаунты,
            # а не про чат. Так детекция ограничения чата ловит и случай, когда
            # чат прикрыли ПОСЛЕ части приглашений (а не только с нуля).
            if ok_n:
                _chan_no_rights_accs.clear()
            if _invite_method == "link" and not by_phone and ok_n:
                # Метод «ссылка в ЛС» — это личные сообщения: учитываем их
                # построчно, как рассылка, иначе дневной лимит ЛС их не видит.
                try:
                    from services import account_budget as _ab_link
                    await _ab_link.record_actions(pool, owner_id, acc_id, "dm", ok_n,
                                                  result="sent", operation_id=op_id)
                except Exception:
                    log_exc_swallow(log, "mass_invite: dm record failed")

            # Безопасный режим: копим состояние по чату и держим темп.
            if _safe_mode:
                from services import smart_invite as _si
                # Пакетно: раньше здесь было по вызову на цель, и учёт съедал до
                # двадцати обращений к БД на батч из пяти — последовательно,
                # внутри цикла инвайта, то есть прямо замедляя прогон.
                await _si.note_sent(pool, owner_id, _group_key, n=attempted)
                await _si.note_outcome(pool, owner_id, _group_key, "joined", n=ok_n)
                # Флуд при инвайте в чат трактуем и как сигнал заморозки ПРИЁМА —
                # чат отвечает flood не только аккаунту. Ставим паузу чата.
                if res.get("peer_flood") or res.get("flood_wait"):
                    await _si.note_outcome(pool, owner_id, _group_key, "chat_flood")
                # Пауза между батчами по решению governor'а (джиттер, без ровной
                # машинной частоты) — только если что-то реально отправили.
                if attempted:
                    _d2 = await _si.can_invite(pool, owner_id, _group_key)
                    if _d2.next_delay_sec > 0:
                        # Пауза до двух минут: слышит отмену. Выход раньше срока
                        # не ускоряет приглашения — следующая рассылка идёт только
                        # после проверки отмены в начале круга `_iter_round`,
                        # то есть при отмене её уже не будет.
                        await _pause_watching_for_cancel(
                            pool, op_id, min(_d2.next_delay_sec, 120.0),
                            "mass_invite_batch_pace")

            step += attempted
            if attempted:
                _used_accounts.add(acc_id)
                _daily_capped.discard(acc_id)  # сработал → уже не «только из-за лимита»
            budget[acc_id] = max(0, cap - attempted)
            if attempted:
                await pool.execute(
                    "UPDATE operation_queue SET done_items=done_items+$2 WHERE id=$1",
                    op_id, attempted,
                )
            if leftover:
                await _give_back(queue, leftover)

            # Цели, отклонённые приватностью — кандидаты на промоут-трюк.
            if _promoter is not None and _promote_trick:
                _privacy_blocked.extend(res.get("privacy_failed") or [])
            # Классифицируем причины отказов + ПИШЕМ по каждой цели в лог операции,
            # чтобы CSV показывал, КТО и ПОЧЕМУ не добавлен (раньше per-target лога
            # инвайта не было — «Ошибок: 7» без деталей).
            # Причины отказов движок теперь отдаёт СТРУКТУРОЙ (fail_kinds).
            # Разбор английского текста ошибок оставлен запасным путём — для
            # движков «через админку» и «ссылка в ЛС», которые его пока не дают.
            _kinds = res.get("fail_kinds")
            if _kinds:
                for _k, _n in _kinds.items():
                    _fail_reasons[_k] = _fail_reasons.get(_k, 0) + int(_n)
            for _e in (res.get("errors") or []):
                # «account error: …» — отказ аккаунту (флуд/права), а не цели:
                # цель вернулась в очередь, в отказы по целям его не считаем.
                if not _kinds and not str(_e).startswith("account error"):
                    _es = str(_e).lower()
                    if "privacy" in _es:
                        _k = "privacy"
                    elif "not mutual" in _es:
                        _k = "not_mutual"
                    elif _es.startswith("group error"):
                        _k = "perm"
                    elif "flood" in _es:
                        _k = "flood"
                    else:
                        _k = "other"
                    _fail_reasons[_k] = _fail_reasons.get(_k, 0) + 1
                # "{ref}: reason" → target=ref, message=reason; иначе цель — группа.
                _raw = str(_e)
                if _raw.startswith("group error"):
                    _tgt, _msg = "группа", _raw.split(":", 1)[-1].strip()
                elif ": " in _raw:
                    _tgt, _msg = _raw.split(": ", 1)
                else:
                    _tgt, _msg = "—", _raw
                await _journal_write(
                    pool,
                    # Слово статуса — 'error', как у всех провалов цели. Было
                    # 'fail', которого не знает ни один читатель журнала:
                    # счётчик ошибок операции (`status='error'`) показывал
                    # владельцу ноль при любом числе непрошедших целей, а в
                    # покрытие журнала эти строки не шли вовсе. Служебные
                    # строки инвайта из счётчиков исключаются по ИМЕНИ цели
                    # (operation_bus.REAL_TARGET_SQL), а не по слову статуса,
                    # поэтому честное 'error' здесь ничего не раздувает.
                    # Код итога пишется здесь, по корзине отказа (R3): подпись
                    # корзины — русский текст, и по нему справочник код не
                    # выводит — фильтр журнала видел у инвайта одну «Ошибку».
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5,$6)", op_id, step, _tgt[:120], _msg[:200],
                    int(acc_id), _outcomes.invite_kind_code(_msg, inv.FAIL_LABELS))

            # Успешно добавленные цели — тоже в лог (для полного CSV-отчёта: КОГО
            # добавили, а не только кого нет). Успех = попробованные минус явные
            # провалы (приватность + разобранные из errors). Батчем, с потолком.
            if _ok_logged < _OK_LOG_CAP and attempted:
                if by_phone:
                    _succ = [str(x) for x in (res.get("invited_phones") or [])]
                else:
                    _failed_set = {str(x) for x in (res.get("privacy_failed") or [])}
                    for _e in (res.get("errors") or []):
                        _raw = str(_e)
                        if ": " in _raw and not _raw.startswith("group error"):
                            _failed_set.add(_raw.split(": ", 1)[0])
                    _succ = [str(r) for r in tried if str(r) not in _failed_set]
                # без дублей в отчёте (одну цель могли пробовать в двух батчах)
                _succ = [s for s in _succ if s not in _ok_seen]
                _ok_seen.update(_succ)
                _succ = _succ[:max(0, _OK_LOG_CAP - _ok_logged)]
                if _succ:
                    # МАРКЕР ИСХОДА. Ретеншен инвайта (экран мини-аппа и
                    # подсказка организма) считает вступивших запросом
                    # `status='ok' AND message='joined'` — а маркер не писал
                    # НИКТО. Обе функции показывали «нет данных» с самого
                    # своего появления: приток всегда выходил нулём.
                    #
                    # Маркер не декоративный: голого 'ok' для этого мало.
                    # У метода «ссылка в ЛС» успех означает доставленную
                    # ссылку, а не вступление (человек ещё может не войти),
                    # и складывать их в один счётчик значило бы завышать
                    # ретеншен. Поэтому исход называется явно.
                    _outcome = "link_sent" if _invite_method == "link" else "joined"
                    # Громкий писатель: пропавшая отметка «ok» значит, что
                    # людей пригласили, а повтор прогона пригласит их СНОВА —
                    # в самой баноопасной операции продукта. Прежний
                    # `pool.executemany` в гасителе исключений терял её без
                    # следа; эта же отметка кормит экран ретеншена
                    # (`status='ok' AND message='joined'`), так что её потеря
                    # обнуляла и приток.
                    await _journal_writemany(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id) "
                        "VALUES($1,$2,$3,'ok',$4,$5)",
                        [(op_id, step, s[:120], _outcome, int(acc_id)) for s in _succ],
                        log_ctx=f" op={op_id}", where="mass_invite_ok")
                    _ok_logged += len(_succ)

            # Группа закрыта/нет прав — это не про аккаунт, это про цель. Раньше
            # об неё по очереди разбивался весь флот; теперь останавливаемся сразу.
            _gerr = next((str(e) for e in (res.get("errors") or [])
                          if str(e).startswith("group error")), "")
            if _gerr:
                await bump_daily_stats(pool, acc_id, ok=ok_n, fail=fail_n, invites=ok_n)
                if sent_group != group:
                    # Батч того же чанка, ушедший в канал, который уже сменили:
                    # его цели вернулись в очередь, новый канал он не закрывает.
                    continue
                _group_reason = _gerr.split("group error:", 1)[-1].strip()
                if await _rotate_daughter(_group_reason):
                    continue
                if await _switch_channel(
                        _group_reason,
                        _ovf.ST_FULL if "лимит участников" in _group_reason else _ovf.ST_BURNED):
                    continue
                group_broken = True
                log.warning(
                    "mass_invite op=%d: группа %s недоступна (%s) — остановка, чтобы не жечь флот",
                    op_id, group, _group_reason[:120],
                )
                # НЕ break: батчи текущего чанка уже разосланы параллельно —
                # их результаты нужно досчитать. Флаг group_broken не даст
                # _iter_round набрать следующий чанк, и круг остановится.
                continue

            # Забанен/отозван САМ инвайтер (self-ban). Цели уже обработаны выше:
            # хвост (untried) вернулся в очередь, реально добавленные — в дедуп.
            # Здесь только выводим аккаунт из круга и пишем в пульс здоровья — это
            # бан/отзыв АККАУНТА, а не провал целей. Раньше это ловилось как провал
            # цели (FAIL_RESTRICTED/FAIL_BANNED) → цель списывалась и дедупилась
            # навсегда, и человек больше не дозывался (жалоба владельца).
            if res.get("account_dead"):
                if ok_n or fail_n:
                    await bump_daily_stats(pool, acc_id, ok=ok_n, fail=fail_n, invites=ok_n)
                retired.add(acc_id)
                await _release_admin_seat(acc_id)
                _reason_sb = res.get("account_dead_reason") or "banned"
                try:
                    if _reason_sb == "session":
                        # Мёртвая/отозванная сессия — выводим из выборки до
                        # переавторизации (как в mass_publish).
                        await _safe_execute(
                            pool, "UPDATE tg_accounts SET is_active=FALSE, "
                            "acc_status='session_expired', status_reason=$2 "
                            "WHERE id=$1 AND is_active=TRUE",
                            acc_id, "Инвайт: сессия отозвана/недействительна")
                    elif _reason_sb != "channel_ban":
                        # Бан самого аккаунта Telegram'ом (спам/деактивация):
                        # помечаем и дёргаем Anti-Storm (волна банов → сон флота).
                        await _safe_execute(
                            pool, "UPDATE tg_accounts SET is_active=FALSE, "
                            "acc_status='banned', status_reason=$2 "
                            "WHERE id=$1 AND is_active=TRUE",
                            acc_id, "Инвайт: аккаунт заблокирован Telegram")
                        await _on_account_banned(pool, owner_id, acc_id, "invite", bot=bot)
                    # channel_ban: в других каналах аккаунт жив — не деактивируем,
                    # только вывели из круга на этот прогон.
                except Exception as _sbe:
                    log.debug("mass_invite op=%d: self-ban pulse acc=%s: %s",
                              op_id, acc_id, _sbe)
                log.warning(
                    "mass_invite op=%d: инвайтер #%s заблокирован/отозван (%s) — "
                    "выведен из круга, цели остались в очереди", op_id, acc_id, _reason_sb)
                continue

            if res.get("peer_flood") or res.get("flood_wait"):
                log.warning(
                    "mass_invite op=%d acc=%s %s — cooldown+switch", op_id, acc.get("id"),
                    "PeerFlood" if res.get("peer_flood") else f"FloodWait {res.get('flood_wait')}s",
                )
                await bump_daily_stats(pool, acc_id, floods=1, ok=ok_n,
                                       fail=fail_n, invites=ok_n)
                await _rest_invite_account(acc["id"], res)
                retired.add(acc_id)
                await _release_admin_seat(acc_id)
                # Стоп-кран: подряд-флуды без успеха = флот перегрет. Успех сбросил
                # бы счётчик ниже; здесь — только флуды. При пороге останавливаем всю
                # операцию, чтобы не жечь оставшиеся аккаунты в бан.
                flood_streak += 1
                _now_f = time.monotonic()
                _flood_times.append(_now_f)
                # в окне держим только свежие отметки
                _flood_times[:] = [t for t in _flood_times if _now_f - t <= _flood_window_sec]
                # Суточный (длинный) флуд считаем отдельно и вне окна: это уже бан на
                # приглашения, а не темп. Успех его НЕ обнуляет — потолок никуда не делся.
                if int(res.get("flood_wait") or 0) >= _long_flood_s:
                    _long_floods += 1
                if _flood_stop_streak or _long_flood_stop:
                    # Шторм — это кучность флудов, а не их общее число за прогон.
                    _storm_now = _flood_stop_streak and len(_flood_times) >= _flood_stop_streak
                    # Отдельный случай: флот не дал НИ ОДНОГО успеха и уже столько
                    # раз получил флуд. Тогда дело не в хвосте очереди — работать
                    # нечем, и продолжать значит жечь аккаунты впустую.
                    _dead_start = (total_ok == 0 and _flood_stop_streak
                                   and flood_streak >= _flood_stop_streak)
                    # Несколько суточных банов = флот у жёсткого потолка по этому чату:
                    # каждый следующий аккаунт тоже уйдёт в суточный бан. Стоп раньше.
                    _long_storm = _long_flood_stop and _long_floods >= _long_flood_stop
                    if (_storm_now and not _dead_start and not _long_storm
                            and await _switch_channel(
                                f"флуд: {len(_flood_times)} за "
                                f"{_flood_window_sec // 60} мин", _ovf.ST_BURNED)):
                        # Кучные флуды в этом канале — переходим в следующий
                        # канал резерва. Зафлуженные аккаунты уже выбыли и
                        # отдыхают; окно шторма считаем заново для нового
                        # канала. Суточные баны (_long_floods) не обнуляются:
                        # это потолок аккаунтов, а не канала.
                        _flood_times.clear()
                        flood_streak = 0
                    elif _storm_now or _dead_start or _long_storm:
                        flood_storm = True
                        log.warning(
                            "mass_invite op=%d: стоп операции (флот перегрет) — "
                            "%d флудов за %dс, %d суточных банов%s",
                            op_id, len(_flood_times), _flood_window_sec, _long_floods,
                            (", успехов нет вовсе" if _dead_start else
                             ", флот у суточного потолка приглашений" if _long_storm else ""),
                        )
                        # НЕ break: результаты уже разосланного чанка досчитываем;
                        # флаг flood_storm остановит набор следующего чанка.
                continue

            if attempted == 0:
                # Ни одной попытки без флуда = аккаунт не смог подключиться.
                _errs = "; ".join(str(e) for e in (res.get("errors") or []))
                log.warning(
                    "mass_invite op=%d acc=%s: батч не отработан (%s) — выведен из круга",
                    op_id, acc.get("id"), _errs[:120],
                )
                retired.add(acc_id)
                await _release_admin_seat(acc_id)
                _noconnect_errs.append(_errs[:160] or "аккаунт не ответил (сессия/сеть)")
                continue

            await bump_daily_stats(pool, acc_id, ok=ok_n, fail=fail_n, invites=ok_n)
            if ok_n:
                flood_streak = 0  # реальный успех разрывает серию флудов
            await _invite_learn_ok(acc_id, ok_n)
            if budget[acc_id] <= 0:
                # Аккаунт честно отработал свой батч до конца — ГЛАВНЫЙ случай
                # ротации мест админа: если он держал место (был промоутнут),
                # оно освобождается для следующего в очереди ПРЯМО СЕЙЧАС, а не
                # простаивает у отработавшего аккаунта до самого конца прогона.
                retired.add(acc_id)
                await _release_admin_seat(acc_id)
            await _humanize(acc)
            # Пауза темпа — через дверь, ждущую отмену. Ранний выход из неё не даёт
            # ни одного лишнего инвайта: батчи этого чанка уже разосланы (фаза B
            # в `_iter_round` бьёт их параллельно), а следующий чанк `_iter_round`
            # не наберёт — он сверяет отмену между чанками. Без двери «Стоп» ждал
            # суммы этих пауз по всему чанку, то есть минуты на самой
            # баноопасной операции продукта — ровно тогда, когда владелец жмёт
            # «Стоп» потому, что увидел ограничения.
            await cancellable_pause(pool, op_id, _invite_pause(acc_id), "mass_invite")

        # Лимит приглашённых на канал достигнут — следующий канал резерва.
        # Резерва нет — канал полон по решению оператора, останавливаемся:
        # продолжение в тот же полный канал не планируется (group_broken).
        # Канал заполнен — следующий канал резерва. Решение по РЕАЛЬНОМУ числу
        # участников (а не по числу отправленных инвайтов): если часть
        # приглашённых вышла, канал реально держит меньше лимита — дозабиваем, а
        # не ротируем рано. Реальное число перечитываем не чаще _MEMBERS_RECHECK
        # инвайтов, и обязательно когда по отправленным уже дотянули до лимита.
        if (_per_channel_limit and (q_users or q_phones)
                and not group_broken and not flood_storm):
            if _chan_ok >= _per_channel_limit and (
                    _chan_members < 0 or (_chan_ok - _chan_members_at_ok) >= _MEMBERS_RECHECK):
                await _refresh_chan_members()
            _fill = _chan_members if _chan_members >= 0 else _chan_ok
            if _fill >= _per_channel_limit:
                _lim_why = (f"канал заполнен: {_fill} подписчиков (лимит {_per_channel_limit})"
                            if _chan_members >= 0
                            else f"лимит {_per_channel_limit} приглашённых на канал")
                if not await _switch_channel(_lim_why, _ovf.ST_FULL):
                    group_broken = True
                    _group_reason = _lim_why + (" — резерв каналов закончился"
                                                if _use_overflow else "")
                continue

        if not progressed:
            break

    # ── Промоут-трюк для заблокированных приватностью целей ───────────────────
    # Прямой инвайт их не взял; аккаунт-админ с add_admins пробует добавить через
    # выдачу/снятие админки. Ограничиваем объём, уважаем флуд/отмену/лимит прогона.
    _trick_ok = 0
    _seen_pt: set = set()
    _all_blocked_uniq = [x for x in _privacy_blocked
                         if not (str(x) in _seen_pt or _seen_pt.add(str(x)))]
    # Кого не взял НИ ОДИН способ — кандидат на финальный фолбэк (ссылка в ЛС)
    # ниже. По умолчанию — все (трюк мог не запуститься вовсе); сужаем по факту.
    _still_blocked: list = list(_all_blocked_uniq)
    _trick_skipped_flood = False
    if _promoter is not None and _promote_trick and _all_blocked_uniq and _promoter_resting():
        # Промоутер в этом прогоне уже словил флуд (или сейчас на паузе). Раньше
        # трюк всё равно запускался им — до 400 EditAdmin подряд аккаунтом под
        # действующим ограничением, то есть прямая дорога к бану именно того
        # аккаунта, на котором держится выдача прав всему флоту.
        _trick_skipped_flood = True
        log.warning("mass_invite op=%d: промоут-трюк пропущен — промоутер #%s на паузе "
                    "Telegram", op_id, _promoter["id"])
    elif _promoter is not None and _promote_trick and _all_blocked_uniq and not group_broken \
            and not flood_storm and not await _is_cancelled(pool, op_id):
        from services import mass_inviter_engine as _inv
        _cap = 200 if not _max_invites else max(0, _max_invites - (total_ok + total_fail))
        # Защита промоутера от сотен EditAdmin за прогон (M3): трюк берёт не больше
        # _PROMOTE_TRICK_MAX_PER_RUN целей. Остаток не теряется — он в _never_tried,
        # уйдёт в фолбэк-ссылку ниже и в следующий прогон цепочки.
        _cap = min(_cap, _PROMOTE_TRICK_MAX_PER_RUN)
        _uniq_blocked = _all_blocked_uniq[:_cap]
        _never_tried = _all_blocked_uniq[_cap:]  # не уместились в лимит прогона — не пробовали
        if _uniq_blocked:
            log.info("mass_invite op=%d: промоут-трюк для %d заблокированных целей",
                     op_id, len(_uniq_blocked))
            # Пачками, а не одним вызовом на все 200: между пачками видна отмена
            # операции, и флуд промоутера останавливает трюк сразу, а не после
            # того, как движок сам дойдёт до конца списка.
            _TRICK_CHUNK = 20
            _tried_blocked: list = []
            _trick_added: list = []
            _trick_tried = 0
            try:
                for _ci in range(0, len(_uniq_blocked), _TRICK_CHUNK):
                    _part = _uniq_blocked[_ci:_ci + _TRICK_CHUNK]
                    if _ci and await _is_cancelled(pool, op_id):
                        _tried_blocked.extend(_uniq_blocked[_ci:])
                        break
                    _tr = await _inv.add_via_promote(
                        _promoter["session_str"], dict(_promoter), group, _part,
                        on_attempt=_premark_batch)
                    _part_ok = int(_tr.get("ok") or 0)
                    _trick_ok += _part_ok
                    _trick_tried += len(_part) - len(_tr.get("untried") or [])
                    # still_blocked — РЕАЛЬНО не добавленные (не все при частичном
                    # успехе: раньше при trick_ok>0 в invited_this_run уходил ВЕСЬ
                    # пакет, и реально не добавленные никогда не получали
                    # повторной попытки/фолбэка — тихая потеря цели).
                    _part_blocked = list(_tr.get("still_blocked") or [])
                    _tried_blocked.extend(_part_blocked)
                    _admins_left.extend(_tr.get("admins_left") or [])
                    await _note_short_floods(int(_promoter["id"]), _tr.get("short_floods"))
                    if _part_ok:
                        _pb_keys = {str(v) for v in _part_blocked}
                        _part_added = [x for x in _part if str(x) not in _pb_keys]
                        _trick_added.extend(_part_added)
                        await _remember_invited(_part_added)
                        await bump_daily_stats(pool, int(_promoter["id"]),
                                               ok=_part_ok, invites=_part_ok)
                        # done_items НЕ трогаем: эти цели уже посчитаны прогрессом в
                        # основном цикле (как privacy-отказ). Трюк их ПЕРЕВОДИТ из
                        # провала в успех, а не добавляет новую обработанную цель —
                        # иначе прогресс переваливал за 100% (жалоба владельца).
                    if _tr.get("peer_flood") or _tr.get("flood_wait"):
                        # Пауза промоутеру — та же запись в пульс, что у инвайтеров.
                        await _rest_invite_account(int(_promoter["id"]), _tr)
                        _tried_blocked.extend(_uniq_blocked[_ci + len(_part):])
                        log.warning("mass_invite op=%d: промоут-трюк остановлен — "
                                    "флуд промоутера", op_id)
                        break
                    if _tr.get("no_rights"):
                        _tried_blocked.extend(_uniq_blocked[_ci + len(_part):])
                        break
                    if _tr.get("chat_full"):
                        # Канал упёрся в лимит участников прямо в трюке. Отмечаем
                        # флагом, а не прямым mark(): финальная запись статуса
                        # канала (ниже, `if _use_overflow:`) всё равно перезапишет
                        # его — там и учтём флаг, пометив канал ЗАПОЛНЕННЫМ.
                        # Иначе продолжение операции возьмёт этот же полный канал
                        # как «активный» и встанет на 0 (жалоба: #242 стартовало в
                        # переполненном @Dubai_Myau → «работали 0 из 34»). НЕ ставим
                        # group_broken: при наличии резерва продолжение обязано уйти
                        # в следующий канал, а group_broken отменил бы продолжение.
                        _trick_chat_full = True
                        _tried_blocked.extend(_uniq_blocked[_ci + len(_part):])
                        break
                total_ok += _trick_ok
                # Цели, добавленные трюком, были посчитаны как провал (privacy) в
                # основном цикле — переводим их из провала в успех, иначе одна
                # цель сидела и в total_fail, и в total_ok (двойной счёт, итог
                # «добавлено+ошибок» превышал размер аудитории).
                total_fail = max(0, total_fail - _trick_ok)
                _still_blocked = _tried_blocked + _never_tried
                await _journal_write(
                    pool, "INSERT INTO operation_log(op_id, step_num, target, status, message) "
                    "VALUES($1,0,'promote_trick',$2,$3)", op_id,
                    # Слово статуса — из словаря читателей журнала ('fail' не
                    # знает никто). Счётчики провалов служебные строки не
                    # считают по ИМЕНИ цели (operation_bus.REAL_TARGET_SQL), а
                    # не по слову статуса, поэтому 'error' здесь безопасен.
                    "ok" if _trick_ok else "error",
                    f"добавлено промоут-трюком: {_trick_ok}/{max(_trick_tried, _trick_ok)}")
            except Exception as _te:
                log.warning("mass_invite op=%d: промоут-трюк сбой: %s", op_id, _te)
                total_ok += _trick_ok
                total_fail = max(0, total_fail - _trick_ok)
                # Сбой посреди пачек: всё, что не подтверждено как добавленное,
                # остаётся кандидатом на фолбэк (ссылка в ЛС).
                _added_keys = {str(v) for v in _trick_added}
                _still_blocked = [x for x in _uniq_blocked
                                  if str(x) not in _added_keys] + _never_tried
    if _trick_chat_full and _still_blocked:
        # Канал переполнился в трюке — недобавленных возвращаем в очередь, чтобы
        # продолжение доинвайтило их в СЛЕДУЮЩИЙ резервный канал, а не потеряло
        # (жалоба владельца: «доинвайтить всех, кто упал по лимиту канала»). В
        # журнал приглашённых они не писались, повтор их возьмёт. Это цели из
        # username-пути (_privacy_blocked) — место им в q_users.
        await _give_back(q_users, list(_still_blocked))
        _still_blocked = []
    if _admins_left and _promoter is not None and not _promoter_resting():
        # Снятие сорвалось не из-за флуда промоутера (обрыв, таймаут, флуд
        # другого инвайтера) — ещё одна попытка промоутером: снять права может
        # тот, кто их выдал, или создатель канала.
        from services import mass_inviter_engine as _inv_rv
        try:
            _rv = await _inv_rv.revoke_promoted(
                _promoter["session_str"], dict(_promoter), group, _admins_left)
            _admins_left = list(_rv.get("left") or [])
        except Exception as _re:
            log.warning("mass_invite op=%d: повторное снятие админки: %s", op_id, _re)
    if _admins_left:
        log.warning("mass_invite op=%d: права админа не сняты у %d человек",
                    op_id, len(_admins_left))
        await _journal_write(
            pool, "INSERT INTO operation_log(op_id, step_num, target, status, message) "
            "VALUES($1,0,'promote_trick',$2,$3)", op_id, "error",
            "права админа не сняты: " + ", ".join(str(x) for x in _admins_left[:50]))

    # ── Финальный фолбэк: кого не взял НИ ОДИН способ — ссылка в ЛС ───────────
    # Явный запрос владельца: "тех кого не удаётся заинвайтить никаким способом
    # нужно приглашать через сообщение со ссылкой". Наименее баноопасный метод
    # из всех (человек вступает сам) — подходящий именно для целей, на которых
    # уже отработали прямой инвайт И промоут-трюк и оба отказали.
    _link_fallback_ok = 0
    _link_fallback_left = 0
    if _link_fallback and _invite_link and _still_blocked and not group_broken \
            and not _trick_chat_full \
            and not flood_storm and not await _is_cancelled(pool, op_id):
        from services import mass_inviter_engine as _inv2
        _seen_lf: set = set()
        _uniq_fallback = [x for x in _still_blocked
                          if not (str(x) in _seen_lf or _seen_lf.add(str(x)))]
        _lf_cap = 200 if not _max_invites else max(0, _max_invites - (total_ok + total_fail))
        _uniq_fallback = _uniq_fallback[:_lf_cap]
        # Отправители — живые аккаунты флота, по небольшой порции на каждого.
        #
        # Раньше ВСЕ ссылки слал один аккаунт (промоутер, если был) одним
        # вызовом с потолком 180 секунд. На 200 целей при паузе 2,5–5с между
        # сообщениями это физически не помещалось: вызов обрывался по таймауту
        # примерно на сороковом сообщении, в отчёт уходило «доставлено 0», а
        # разосланные ссылки не учитывались нигде. Плюс 200 ЛС незнакомым людям
        # подряд с одного аккаунта — ровно то, за что Telegram даёт PeerFlood, и
        # получал его самый ценный аккаунт инвайта. Флуд при этом не записывался.
        #
        # Теперь: аккаунты, словившие флуд в этом прогоне, не шлют; промоутер —
        # последним; флуд отправителя записывается в пульс, а его остаток
        # переходит следующему.
        _pid = int(_promoter["id"]) if _promoter is not None else None
        _senders = [a for a in accounts
                    if a.get("session_str") and int(a["id"]) not in _flooded_ids
                    and int(a["id"]) != _pid]
        if _promoter is not None and _promoter.get("session_str") and not _promoter_resting():
            _senders.append(_promoter)
        _LF_PER_SENDER = 20
        _lf_queue: deque = deque(_uniq_fallback)
        _lf_tried = 0
        if _uniq_fallback and _senders:
            log.info("mass_invite op=%d: ссылка в ЛС для %d недостижимых целей "
                     "(отправителей: %d)", op_id, len(_uniq_fallback), len(_senders))
        from services import account_budget as _lf_budget

        async def _lf_send(_snd) -> bool:
            """Одна порция ссылок одним отправителем. False — отправитель выбывает."""
            nonlocal _link_fallback_ok, _lf_tried
            _sid = int(_snd["id"])
            _part = _take(_lf_queue, _LF_PER_SENDER)
            try:
                # Потолок с запасом на КАЖДОЕ сообщение (45с на отправку, пауза,
                # одна короткая пауза Telegram с повтором): обрыв посреди порции
                # оставил бы разосланное неучтённым.
                _lf = await asyncio.wait_for(
                    _inv2.invite_via_link_batch(
                        _snd["session_str"], dict(_snd), _invite_link,
                        _part, _link_msg, _pace_mult,
                        on_attempt=_premark_batch),
                    timeout=120 + 120 * len(_part))
            except Exception as _lfe:
                # Порцию назад НЕ возвращаем: часть ссылок могла уйти, и второй
                # отправитель написал бы тем же людям повторно.
                log.warning("mass_invite op=%d: фолбэк-ссылка в ЛС сбой у #%s: %s",
                            op_id, _sid, _lfe)
                return False
            _ok_lf = int(_lf.get("ok") or 0)
            _untried_lf = list(_lf.get("untried") or [])
            _lf_tried += len(_part) - len(_untried_lf)
            await _note_short_floods(_sid, _lf.get("short_floods"))
            if _ok_lf:
                _link_fallback_ok += _ok_lf
                await bump_daily_stats(pool, _sid, ok=_ok_lf, invites=_ok_lf)
                # ЛС учитываются построчно — так их видит дневной лимит рассылок,
                # и кампания в тот же день не перебирает аккаунт сверх лимита.
                await _lf_budget.record_actions(pool, owner_id, _sid, "dm", _ok_lf,
                                                result="sent", operation_id=op_id)
                # done_items НЕ трогаем: эти цели уже посчитаны прогрессом в
                # основном цикле (privacy-отказ). Фолбэк переводит их из провала в
                # успех, а не добавляет новую обработанную цель (прогресс >100%).
            if _untried_lf:
                await _give_back(_lf_queue, _untried_lf)
            if _lf.get("peer_flood") or _lf.get("flood_wait"):
                await _rest_invite_account(_sid, _lf)
                return False
            return True

        # Круги по живым отправителям, по порции на каждого за круг: нагрузка
        # ложится на флот ровно, а не «выжать один аккаунт, потом следующий».
        # Отправитель со флудом или сбоем из кругов выбывает.
        _lf_live = list(_senders)
        _lf_stop = False
        while _lf_queue and _lf_live and not _lf_stop:
            for _snd in list(_lf_live):
                if not _lf_queue:
                    break
                if await _is_cancelled(pool, op_id):
                    _lf_stop = True
                    break
                if not await _lf_send(_snd):
                    _lf_live.remove(_snd)
        _link_fallback_left = len(_lf_queue)
        total_ok += _link_fallback_ok
        # Цели, доставленные ссылкой в ЛС, были посчитаны провалом (privacy) в
        # основном цикле — переводим их из провала в успех (без двойного счёта).
        total_fail = max(0, total_fail - _link_fallback_ok)
        if _uniq_fallback:
            await _journal_write(
                pool, "INSERT INTO operation_log(op_id, step_num, target, status, message) "
                "VALUES($1,0,'link_fallback',$2,$3)", op_id,
                "ok" if _link_fallback_ok else "error",
                f"ссылка в ЛС недостижимым целям: доставлено {_link_fallback_ok}/"
                f"{max(_lf_tried, _link_fallback_ok)}"
                + (f", не успели отправить: {_link_fallback_left}" if _link_fallback_left else ""))

    # Цепочка каналов: записать итог текущего канала. Флуд без резерва канал не
    # закрывает — продолжение завтра начнёт с него же; закрытым/полным он
    # становится только по ошибке самого канала или лимиту оператора.
    if _use_overflow:
        _chan_ok += _trick_ok
        _chan_trail[-1]["ok"] += _trick_ok
        _final_st = _ovf.ST_ACTIVE
        _final_reason = ""
        if group_broken:
            _final_st = _ovf.ST_FULL if "лимит" in (_group_reason or "") else _ovf.ST_BURNED
            _final_reason = _group_reason
        elif _trick_chat_full:
            # Промоут-трюк упёрся в лимит участников канала. Фиксируем ЗАПОЛНЕН,
            # иначе продолжение возьмёт этот же полный канал как активный и встанет
            # на 0 (жалоба #242: продолжение стартовало в переполненном @Dubai_Myau
            # → «работали 0 из 34»). group_broken не ставили — продолжение должно
            # уйти в следующий резервный канал, а не отмениться.
            _final_st = _ovf.ST_FULL
            _final_reason = "лимит участников Telegram (выявлен промоут-трюком)"
        await _ovf.mark(pool, owner_id, _chain_key, group, _cur_chan_id, _final_st,
                        ok_delta=_chan_ok, reason=_final_reason, op_id=op_id)
        if _final_reason:
            _chan_trail[-1]["why"] = _chan_trail[-1]["why"] or _final_reason

    # Запомнить обработанные цели, чтобы следующий прогон их не тыкал повторно.
    # Страховка: цели пишутся в дедуп по ходу прогона (_remember_invited), и к
    # этому моменту новых обычно нет. Вызов оставлен на случай пути, который
    # пополнил набор мимо помощника — запись идемпотентна.
    await _record_invited_targets(pool, owner_id, _group_key, op_id, invited_this_run)

    total = total_ok + total_fail
    _left = len(q_users) + len(q_phones)

    # Человекочитаемый разбор ошибок — чтобы «Ошибок: 7» не читалось как поломка.
    _reason_labels = dict(inv.FAIL_LABELS)
    _fail_breakdown = " · ".join(
        f"{_reason_labels.get(k, k)}: {v}"
        for k, v in sorted(_fail_reasons.items(), key=lambda kv: -kv[1]) if v)
    # Подсказка по КРУПНЕЙШЕЙ корзине отказов: цифра без действия оператору
    # ничего не даёт — «👻 нет в Telegram: 812» означает «почистите базу», а
    # «🔒 приватность: 812» — «смените метод на ссылку в ЛС».
    _top_reason = max(_fail_reasons.items(), key=lambda kv: kv[1])[0] if _fail_reasons else ""
    _fail_advice = inv.FAIL_ADVICE.get(_top_reason, "") if total_fail else ""

    # ── Остаток не бросаем: продолжим, когда лимиты обновятся ────────────────
    # Суточный лимит на аккаунт консервативен по умолчанию (холодный старт — 15).
    # У пользователя с одним-двумя аккаунтами и большой аудиторией первый прогон
    # закрывает лишь её часть. Раньше остаток исчезал вместе с операцией: в итоге
    # писалось «осталось N», и дальше пользователь должен был вспомнить и
    # запустить заново. Снаружи это выглядит как «инвайт не доработал» или вовсе
    # «не работает».
    #
    # Теперь остаток уезжает в ОТДЕЛЬНУЮ операцию на завтра. Не продолжаем, если
    # флот перегрет (flood_storm) или группа закрыта — там проблема не в лимитах,
    # и повтор только навредит.
    # Все аккаунты не подключились (сессия/сеть) и ни один не сработал — это НЕ про
    # суточные лимиты. Продолжать «завтра» бессмысленно: те же мёртвые/задублированные
    # сессии упадут так же (и так до _MAX_INVITE_CHAIN дней холостых операций). Не
    # планируем продолжение — вместо ложной надежды даём честную причину и что делать.
    _all_failed_connect = (len(_used_accounts) == 0) and bool(_noconnect_errs)

    _next_op = None
    _chain = int(params.get("invite_chain") or 0)
    # Перегрев флота больше НЕ отменяет продолжение: раньше остаток целей
    # исчезал вместе с операцией, хотя отчёт сам советовал «дайте отдохнуть и
    # повторите позже». PeerFlood/FloodWait лечатся отдыхом, и продолжение
    # уезжает на следующий запуск — так цель достигается без сжигания флота.
    from services import invite_recovery as _irec

    _cont_ok, _cont_why = _irec.should_schedule_continuation(
        left=_left, group_broken=group_broken,
        all_failed_connect=_all_failed_connect,
        chain=_chain, max_chain=_MAX_INVITE_CHAIN, flood_storm=flood_storm,
        ok_count=total_ok)
    if _cont_ok:
        if not await _is_cancelled(pool, op_id):
            _next_op = await _schedule_invite_continuation(
                pool, owner_id, params, list(q_users), list(q_phones), _chain + 1)

    # Честный учёт задействования аккаунтов (ответ на «выбрал 28, работали ~20»).
    # Не задействованы = отобранные, прошедшие карантин, но ни разу не сработавшие
    # (суточный лимит / мёртвая сессия / сбой подключения).
    _engaged_n = len(_used_accounts)
    _idle_n = max(0, len(accounts) - _engaged_n)

    # Разбор «не ответили» по ПРИЧИНЕ (живой прогон, операция #90: 43 из 51 —
    # единое непрозрачное число, оператор не мог понять, мёртвые ли это сессии,
    # мёртвые прокси или что-то ещё, и раз за разом впустую тратил на них
    # попытки). errors[] от каждого сбоя подключения уже лежат в _noconnect_errs
    # — просто нигде не считались по типам. См. invite_recovery.classify_noconnect_error.
    from services import invite_recovery as _irec2
    _noconnect_reasons: dict[str, int] = {}
    for _ne in _noconnect_errs:
        _nk = _irec2.classify_noconnect_error(_ne)
        _noconnect_reasons[_nk] = _noconnect_reasons.get(_nk, 0) + 1
    _noconnect_breakdown = " · ".join(
        f"{_irec2.NOCONNECT_LABELS.get(k, k)}: {v}"
        for k, v in sorted(_noconnect_reasons.items(), key=lambda kv: -kv[1]) if v)

    _acc_parts = []
    if _quarantined_n:
        _acc_parts.append(f"🚫 в карантине (риск бана): {_quarantined_n}")
    if _include_risky and _risky_forced:
        _acc_parts.append(f"⚠️ включены рисковые ПРИНУДИТЕЛЬНО (кулдаун/карантин сняты): {_risky_forced}")
    if _daily_capped:
        _acc_parts.append(f"⏳ исчерпан суточный лимит: {len(_daily_capped)}")
    if _given_back_n:
        _acc_parts.append(f"🔀 отдано другим параллельным операциям владельца: {_given_back_n}")
    _idle_other = _idle_n - len(_daily_capped)
    if _idle_other > 0:
        _acc_parts.append(f"⚪ не ответили (сессия/сеть): {_idle_other}"
                           + (f" [{_noconnect_breakdown}]" if _noconnect_breakdown else ""))
    # Предупреждение о риске: аккаунты БЕЗ назначенного прокси могли работать
    # напрямую с IP хоста (разрешено политикой allow_direct как последний резерв,
    # но это риск блокировок). Показываем оператору — это его сигнал назначить прокси.
    _no_proxy_n = sum(
        1 for a in accounts
        if int(a["id"]) in _used_accounts
        and not (str(a.get("proxy_url") or "").strip() or a.get("proxy_id")))
    _proxy_warn = (
        f"\n⚠️ Без прокси (прямой выход с IP хоста, риск блокировок): {_no_proxy_n} — "
        "назначьте прокси для изоляции." if _no_proxy_n else "")
    _acc_line = (
        f"\n👤 Аккаунты: работали {_engaged_n} из {_selected_n}"
        + (("\n   " + " · ".join(_acc_parts)) if _acc_parts else "")
        + _proxy_warn
    ) if _selected_n else ""

    # Подсказка по КРУПНЕЙШЕЙ корзине сбоя подключения (для «одного прохода без
    # ошибок»): сырой английский текст Telethon пользователю не нужен — нужна
    # причина + действие. Раньше ловились только 2 конкретные подстроки на весь
    # список сразу — прокси/таймаут/занятая сессия оставались без единого совета.
    _sess_hint = ""
    if _noconnect_reasons:
        _top_nc = max(_noconnect_reasons.items(), key=lambda kv: kv[1])[0]
        if _top_nc == _irec2.NOCONNECT_AUTH_CONFLICT:
            _sess_hint = (
                "\n⚠️ Кратковременный конфликт: сессия шла с двух IP одновременно "
                "(AUTH_KEY_DUPLICATED). Аккаунты НЕ отключены — это временно. Обычно "
                "это ЭТА ЖЕ сессия, активная где-то ещё (телефон/другой софт), либо "
                "нестабильный IP без прокси. Дайте каждому аккаунту свой прокси "
                "(стабильный IP); если нужен отдельный от телефона сеанс — переавторизуйте "
                "здесь: у каждого устройства свой ключ, они спокойно сосуществуют. "
                "Повторите инвайт — при снятии конфликта аккаунты подключатся."
            )
        else:
            _nc_advice = _irec2.NOCONNECT_ADVICE.get(_top_nc, "")
            if _nc_advice:
                _sess_hint = f"\n⚠️ {_nc_advice}"

    def _overflow_summary() -> str:
        """Строка итога о цепочке каналов: куда сколько пригласили и почему ушли."""
        if not _use_overflow:
            return ""
        parts = []
        for t in _chan_trail:
            line = f"{str(t['ref'])[:60]} — {t['ok']}"
            if t.get("setup"):
                line += f" [оформлен: {t['setup']}]"
            if t.get("why"):
                line += f" ({str(t['why'])[:80]})"
            parts.append(line)
        out = "\n📺 Каналы: " + " → ".join(parts)
        if _main_setup_note:
            out += f"\n   Главный канал {_main_setup_note}."
        out += (f"\n   В резерве осталось пустых каналов: {len(_reserve)}"
                if _reserve else "\n   ⚠️ Резерв пустых каналов закончился — добавьте новые.")
        if _per_channel_limit:
            out += f"\n   Лимит на канал: {_per_channel_limit} приглашённых."
        return out

    # Метод «ссылка в ЛС» не добавляет насильно — честно называем ok доставкой
    # ссылки, а не вступлением (вступление зависит от согласия человека).
    _method_hdr = {
        "admin": "👥 Инвайтер (через админку): ",
        "link": "🔗 Инвайтер (ссылка в ЛС): ",
    }.get(_invite_method, "👥 Инвайтер: ")
    _ok_word = "📨 Ссылка отправлена" if _invite_method == "link" else "✅ Добавлено"
    summary = (
        f"{_method_hdr}{group}\n"
        f"{_ok_word}: {total_ok}/{total}"
        + _acc_line
        # «Уже в чате» — не новый инвайт: показываем отдельно, чтобы счётчик
        # «добавлено» не был завышен теми, кто и так состоял в чате (жалоба).
        + (f"\n👥 Уже были в чате: {_already_in_total} — это не новый инвайт, "
           "лимиты аккаунтов на них не тратились" if _already_in_total else "")
        # «Мать-Дочка» была не видна в отчёте ВООБЩЕ: ни строки о том, что инвайт
        # шёл в расходную группу, ни счётчика ротаций. Ссылка выше при этом —
        # дочерней группы, а подписана как обычная цель, то есть отчёт выглядел
        # так, будто людей заводили прямо в боевой канал. По такому итогу нельзя
        # понять, работал механизм или нет, — владелец и не мог этого проверить.
        + (f"\n🏪 Витрина: приглашённые попадают в буфер, а в боевой канал их "
           f"пускают волнами по {showcase_layer.wave_size(0)}+ мест — "
           "всплеска вступлений канал не получает."
           if _use_showcase else "")
        + (f"\n🛡 Мать-Дочка: инвайт шёл в расходную группу (ссылка выше), "
           f"боевой канал — {_mother_ref}."
           + (f" Сожжено дочерних за прогон: {_daughter_rotations}."
              if _daughter_rotations else " Дочерняя выдержала прогон.")
           + ("" if _use_showcase else
              "\n   ⚠️ От бана за инвайты это защищает, но приглашённые переходят "
              "в боевой канал по закреплённой ссылке — всплеск вступлений он "
              "получает всё равно. Снимает это витрина (переключатель рядом).")
           if _use_daughter else "")
        + _overflow_summary()
        + (f"\n🛡 Выдана админка инвайтерам: {_promoted_n}" if _promoted_n else "")
        + (f"\n➕ Добавлено промоут-трюком (обход приватности): {_trick_ok}" if _trick_ok else "")
        + (f"\n⚠️ У {len(_admins_left)} добавленных трюком не сняты права админа "
           "(Telegram не дал их снять). Снимите вручную в «Администраторах» канала: "
           + ", ".join(str(x) for x in _admins_left[:10])
           + (" …" if len(_admins_left) > 10 else "") if _admins_left else "")
        + (f"\n🔗 Недостижимым отправлена ссылка в ЛС: {_link_fallback_ok}"
           if _link_fallback_ok else "")
        + (f"\n🔗 Ссылку не успели отправить: {_link_fallback_left} — отправители "
           "выбыли (пауза Telegram или сбой связи)." if _link_fallback_left else "")
        + ("\n⏸ Промоут-трюк пропущен: аккаунт, выдающий права, словил паузу Telegram "
           "в этом прогоне — его берегли от бана." if _trick_skipped_flood else "")
        + (f"\n♻️ Пропущено уже приглашённых: {_deduped}" if _deduped else "")
        + (f"\n♻️ Повторы в списке убраны: {_dup_in_list}" if _dup_in_list else "")
        + (f"\n♻️ Пропущено — их по ходу прогона пригласила другая операция: {_dedup_live}"
           if _dedup_live else "")
        + (f"\n📦 Источник больше {_INVITE_AUDIENCE_CAP} целей — взята первая порция; "
           "остальные подтянутся следующими прогонами." if not _source_exhausted else "")
        + (f"\n🚫 Пропущено из реестра «не приглашать»: {_opted_out}" if _opted_out else "")
        + (f"\n📵 Номеров не в Telegram (пропущены): {_phones_not_found}" if _phones_not_found else "")
        + (f"\n⚠️ Ошибок: {total_fail}"
           + (f"\n   ({_fail_breakdown})" if _fail_breakdown else "")
           + (f"\n   💡 {_fail_advice}" if _fail_advice else "")
           if total_fail else "")
        + (f"\n🤖 Авто-темп: {_auto_reason}" if _auto_reason else "")
        + ("\n🚀 Режим «один проход»: работали до потолка ёмкости по живым сигналам "
           "флуда (без предсказанного суточного лимита)." if _one_pass else "")
        + (f"\n🚫 Не удалось добавлять в чат — операция остановлена.\n   Причина: {_group_reason}"
           if group_broken and _group_reason else
           ("\n🚫 Группа недоступна — операция остановлена" if group_broken else ""))
        # Честное объяснение «почему 0 добавлено», когда дело не в группе/флуде:
        # приватность собеседников добавить нельзя (это ограничение Telegram, не бага).
        + (("\n🔒 Большинство отклонены приватностью получателей — таких Telegram "
            "запрещает добавлять в группы; помогает только их согласие/старый общий чат."
           ) if (total_ok == 0 and not group_broken and not flood_storm
                 and _fail_reasons.get("privacy", 0) + _fail_reasons.get("not_mutual", 0)
                     >= max(1, int(total_fail * 0.5))) else "")
        # Про повтор больше НЕ советуем словами: остаток планируется сам (строка
        # «🔁 Осталось …» ниже). Раньше здесь висел совет «повторите позже», а
        # продолжение при перегреве не создавалось вовсе — цель просто терялась.
        #
        # Счётчик — из окна времени, а не «подряд»: прежняя формулировка
        # обещала пользователю серию, которой не было (6 флудов за 2 часа).
        + (f"\n🛑 Флот перегрет: {len(_flood_times)} флудов за "
           f"{_flood_window_sec // 60} мин — операция остановлена, чтобы не потерять "
           "аккаунты. Кучные флуды означают, что Telegram отвечает флоту как группе; "
           "это временный лимит и снимается отдыхом."
           if flood_storm else "")
        + (f"\n🚫 {_no_rights_retired} аккаунтов без прав админа выведены из круга — их "
           "цели переданы аккаунтам с правами (если инвайтит только создатель, проверьте, "
           "что автовыдача админки прошла)." if _no_rights_retired else "")
        # Честная причина «вступили, но не инвайтят»: без прав приглашать инвайт в
        # чат/канал не стартует. Раньше это пряталось в лог шага promote — теперь в итоге.
        + ("\n🛡 Некому выдать право приглашать: ни один ваш аккаунт не админ этого чата "
           "с правом «Назначать администраторов». Сделайте один аккаунт админом чата (с этим "
           "правом) и включите его в операцию — он автоматически выдаст право приглашать "
           "остальным. Без этого аккаунты вступают, но не инвайтят."
           if _promote_skipped_no_admin and total_ok == 0 else "")
        + (f"\n🛡 Промоутер есть, но {_promote_no_uid} инвайтерам не выдалась админка — "
           "не удалось получить их user_id. Переавторизуйте эти аккаунты в разделе «Аккаунты»."
           if _promote_no_uid and _promoted_n == 0 and total_ok == 0
           and not _promote_skipped_no_admin else "")
        + _sess_hint
        + (f"\n🛑 Инвайт не выполнен: ни один аккаунт не подключился. Остаток {_left} "
           "НЕ отложен — сначала почините аккаунты (см. выше), иначе повтор бесполезен."
           if _all_failed_connect else "")
        + (f"\n🔁 Осталось {_left} — продолжим завтра автоматически (операция #{_next_op})"
           if _next_op else "")
        + (f"\n⏸ Осталось в очереди: {_left} (аккаунты исчерпали лимит на сегодня)"
           if _left and not _next_op and not group_broken and not flood_storm
           and not _all_failed_connect else "")
    )
    # Отработавший флот покидает текущий канал: снять выданную инвайтерам админку
    # и вывести их из канала. Иначе админ-места (лимит Telegram ~50) остаются
    # забиты инвайтерами — в канал нельзя ни назначить свежий флот, ни добавить
    # людей (жалоба владельца: «32 администратора»). При ротации места уже
    # освобождались в _switch_channel; здесь — для последнего/единственного канала
    # в конце прогона. Промоутер (создатель канала) НЕ в _admin_seats — остаётся.
    if _admin_seats:
        try:
            await _release_admin_seats_batch(list(_admin_seats))
        except Exception as _fe:
            log.debug("mass_invite op=%d: финальное освобождение админ-мест: %s", op_id, _fe)
    # Финальная СВЕРКА с реальным списком админов: _admin_seats знает только про
    # места ЭТОГО прогона, а в админах мог остаться флот с прошлых прогонов или с
    # аварийно оборванного запуска (память о тех местах потеряна). Сверяемся с
    # истиной Telegram и дочищаем — чтобы после прогона в админах гарантированно
    # не осталось ни одного нашего инвайтера, кроме промоутера (жалоба владельца
    # «весь флот в админах, инвайтить через админку некуда»).
    try:
        await _reconcile_channel_admins("конец прогона")
    except Exception as _re:
        log.debug("mass_invite op=%d: финальная сверка админов: %s", op_id, _re)

    # Шов «Инвайт → Welcome»: приветствие реально добавленным (если настроено).
    await _chain_welcome(pool, owner_id, op_id, params)
    # no_proxy / no_rights_retired отдаём СТРУКТУРНО, а не только текстом сводки:
    # по ним строятся быстрые действия («назначить прокси», «проверить права»).
    # Раньше отчёт советовал это словами, а кнопки не было — совет уходил в пустоту.
    return {"status": "done", "ok": total_ok, "failed": total_fail,
            "left": _left, "next_op_id": _next_op,
            "worked_accounts": _engaged_n, "noconnect": _idle_other,
            "all_failed_connect": _all_failed_connect,
            "no_proxy": _no_proxy_n, "no_rights_retired": _no_rights_retired,
            "flood_storm": flood_storm, "summary": summary}


# ── Сеттер профилей ───────────────────────────────────────────────────────────


# ── Репортер ──────────────────────────────────────────────────────────────────

async def _diagnose_unused_accounts(
    pool, owner_id: int, requested_ids: list[int] | None, used_ids: set[int],
) -> tuple[str, dict]:
    """Объяснить, ПОЧЕМУ выбранные аккаунты не пошли в работу.

    Жалоба владельца: «массовые жалобы берут один аккаунт вместо заданного
    количества». Причина — защитные гейты (кулдаун после FloodWait, спамблок/бан,
    риск-пульс, занятость другой операцией) молча выкидывают аккаунты из явного
    выбора, и владелец видит «1», не понимая почему. Здесь раскладываем остаток
    по причинам одним запросом — чтобы сводка операции была честной и
    действенной (ждать снятия кулдауна / прогреть / освободить флот).

    requested_ids=None — взять ВЕСЬ флот владельца (для операций без явного
    списка, напр. report_peer по числу аккаунтов). Чтение tg_accounts держим
    ЗДЕСЬ, в помощнике, а не в теле исполнителя: выбор аккаунтов исполнителем —
    только через resource_selector (сторож test_op_worker_single_door_scans).

    Возвращает (готовая строка для сводки, счётчики по причинам).
    """
    if requested_ids is None:
        _fleet = await _safe_fetch(
            pool, "SELECT id FROM tg_accounts WHERE owner_id=$1", owner_id,
            log_ctx=f"[diagnose_fleet owner={owner_id}]")
        requested_ids = [int(r["id"]) for r in (_fleet or [])]
    dropped = [int(a) for a in requested_ids if int(a) not in used_ids]
    if not dropped:
        return "", {}
    rows = await _safe_fetch(
        pool,
        "SELECT id, is_active, (session_str IS NOT NULL) AS has_sess, "
        "COALESCE(acc_status,'active') AS acc_status, "
        "(cooldown_until IS NOT NULL AND cooldown_until > NOW()) AS on_cooldown "
        "FROM tg_accounts WHERE owner_id=$1 AND id = ANY($2::bigint[])",
        owner_id, dropped, log_ctx=f"[diagnose_unused op_owner={owner_id}]")
    by_id = {int(r["id"]): r for r in (rows or [])}
    try:
        _quar = await _infra_mem.quarantined_accounts(pool, dropped)
    except Exception:
        _quar = set()
    counts = {"cooldown": 0, "spamblock": 0, "quarantine": 0, "busy": 0,
              "no_session": 0, "unknown": 0}
    for aid in dropped:
        r = by_id.get(aid)
        if r is None:
            counts["unknown"] += 1
        elif not r["is_active"] or not r["has_sess"]:
            counts["no_session"] += 1
        elif _acc_status.is_dead(r["acc_status"]):
            counts["spamblock"] += 1
        elif r["on_cooldown"]:
            counts["cooldown"] += 1
        elif int(aid) in _quar:
            counts["quarantine"] += 1
        else:
            # Прошёл все статусные гейты, но в работу не попал — значит был занят
            # другой операцией/прогревом на момент захвата.
            counts["busy"] += 1
    labels = [
        ("cooldown", "⏳ на кулдауне (FloodWait)"),
        ("spamblock", "🚫 спамблок/бан/заморозка"),
        ("quarantine", "🛡 риск-пульс (недавние ограничения)"),
        ("busy", "🔄 заняты другой операцией"),
        ("no_session", "⚪ без активной сессии"),
        ("unknown", "❓ не ваши/не найдены"),
    ]
    parts = [f"{txt}: {counts[key]}" for key, txt in labels if counts[key]]
    if not parts:
        return "", counts
    frag = "⚠️ Не пошли в работу " + str(len(dropped)) + ":\n   " + "\n   ".join(parts)
    return frag, counts


# ── Content Clone executor ──────────────────────────────────────────────────


# ── Mini App handlers ─────────────────────────────────────────────────────────


async def _exec_auto_register(
    pool: asyncpg.Pool, bot: Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Батч-регистрация Telegram-аккаунтов через SMS-сервис (5sim/sms-activate).
    params: {count:int, country:str}. Ключи SMS-сервиса берутся из platform_settings."""
    from bot.handlers.auto_registrar import _get_sms_client, _do_batch_register

    try:
        cnt = max(1, min(50, int(params.get("count") or 1)))
    except (TypeError, ValueError):
        cnt = 1
    country = str(params.get("country") or "RU")

    sms_client, service = await _get_sms_client(pool)
    if not sms_client:
        return {"status": "failed",
                "summary": f"⚠️ Не задан API-ключ SMS-сервиса ({service}). "
                           "Админ платформы задаёт ключ в настройках бота."}

    await pool.execute("UPDATE operation_queue SET total_items=$1 WHERE id=$2", cnt, op_id)

    async def _progress(i, ok, failed):
        try:
            await pool.execute(
                "UPDATE operation_queue SET done_items=$1 WHERE id=$2", ok + failed, op_id)
        except Exception as e:
            log.warning("auto_register progress update failed for op %d: %s", op_id, e)
        return not await _is_cancelled(pool, op_id)

    try:
        res = await _do_batch_register(pool, owner_id, country, cnt, sms_client, None,
                                       progress_cb=_progress)
    except Exception as exc:
        log.exception("auto_register op=%d owner=%d", op_id, owner_id)
        return {"status": "failed", "summary": f"⚠️ Ошибка авторегистрации: {str(exc)[:120]}"}

    ok_n = len(res.get("ok", []))
    fail_n = len(res.get("failed", []))
    stopped = str(res.get("stopped") or "")
    await pool.execute("UPDATE operation_queue SET done_items=$1 WHERE id=$2", ok_n + fail_n, op_id)
    if stopped.startswith("⏹"):
        status = "cancelled"
    else:
        status = "done" if ok_n else "failed"
    # Первая причина пропуска — в итог: «0/10» без причины не говорит владельцу,
    # что делать (пополнить сервис номеров, сменить страну, ждать).
    first_fail = (res.get("failed") or [""])[0]
    return {
        "status": status,
        "ok": ok_n,
        "failed": fail_n,
        "summary": (f"📱 Авторег {country}: ✅ {ok_n}/{cnt}" + (f" ⚠️ {fail_n}" if fail_n else "")
                    + (f"\n{stopped}" if stopped
                       else (f"\nПервая причина: {first_fail}" if fail_n and first_fail else ""))),
        # Связка модулей: новые аккаунты сразу в прогрев/проверку (services/op_chain).
        "handoff": {"account_ids": list(res.get("account_ids") or [])},
    }


# Как часто операция сверяется с ходом рассылки. Рассылка пишет прогресс в
# broadcasts каждые 50 отправок, так что чаще смысла нет, а реже — отмена
# отвечала бы слишком долго.
_BROADCAST_POLL_S = 5.0
# Сколько пустых сверок терпим, если задача рассылки исчезла из памяти, а статус
# в БД не терминальный (задача упала с исключением). После этого пробуем поднять
# её один раз — журнал доставок не даст задвоить уже отправленное.
_BROADCAST_ORPHAN_POLLS = 3
_BROADCAST_FINAL = ("done", "partial", "failed", "blocked", "cancelled")


async def _await_broadcast(
    pool: asyncpg.Pool, op_id: int, owner_id: int, bot_id: int, broadcast_id: int, total: int,
    token: str, text: str, user_ids: list, buttons, silent: bool,
) -> dict:
    """Сопроводить рассылку до конца, отражая её ход в операции.

    ПОЧЕМУ ЭТО ЗДЕСЬ. Раньше исполнитель делал ровно три вещи: запускал фоновую
    задачу, писал `done_items = total` и возвращал `done`. То есть операция
    рапортовала «2000/2000, готово» в ту же секунду, когда не было отправлено
    ещё ни одного сообщения. Отсюда три следствия, и все видел владелец:

      * счётчик врал — прогресс операции не имел отношения к доставке, а
        `_progress_monitor` рассылал по нему бодрые отчёты;
      * отменить рассылку через операцию было нельзя: к моменту нажатия
        «Отменить» операция уже терминальна, а задача отправки живёт отдельно и
        про отмену не знает — сообщения продолжали уходить;
      * оборвавшаяся рассылка числилась успешной: операция в `done`, поэтому ни
        сторож зависших, ни повтор её не касались, и половина аудитории молча
        оставалась без сообщения.

    Теперь операция живёт ровно столько, сколько идёт рассылка: `done_items`
    показывает реально обработанных получателей, отмена операции останавливает
    отправку, а итог операции — настоящий итог рассылки (`done` / `partial` /
    `failed` / `cancelled`). Аккаунтов флота эта операция не держит (работа идёт
    через токен бота), поэтому длительность никому не стоит ресурса.
    """
    from services import broadcaster

    orphan_polls = 0
    restarted = False

    while True:
        row = await _safe_fetchrow(
            pool,
            "SELECT status, sent_count, failed_count FROM broadcasts WHERE id=$1",
            broadcast_id, log_ctx=f"[await_broadcast op={op_id}]",
        )
        sent = int((row or {}).get("sent_count") or 0)
        failed = int((row or {}).get("failed_count") or 0)
        status = str((row or {}).get("status") or "")
        done_items = min(sent + failed, total) if total else sent + failed
        await _safe_execute(
            pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
            done_items, op_id, log_ctx=f"[await_broadcast_progress op={op_id}]",
        )

        if await _is_cancelled(pool, op_id):
            await _stop_broadcasts(pool, op_id, owner_id)
            return {
                "status": "cancelled",
                "broadcast_id": broadcast_id,
                "ok": sent, "sent": sent, "failed": failed, "total": total,
                "summary": f"🛑 Рассылка остановлена: отправлено {sent} из {total}",
            }

        if status in _BROADCAST_FINAL:
            if status == "done":
                op_status_out = "done"
                summary = f"📢 Рассылка завершена: доставлено {sent} из {total}"
            elif status == "partial":
                op_status_out = "partial"
                summary = (f"📢 Рассылка завершена частично: доставлено {sent}, "
                           f"не доставлено {failed} из {total}")
            elif status == "cancelled":
                op_status_out = "cancelled"
                summary = f"🛑 Рассылка остановлена: отправлено {sent} из {total}"
            else:
                op_status_out = "failed"
                summary = (f"⚠️ Рассылка не выполнена ({status}): доставлено {sent} "
                           f"из {total}")
            return {
                "status": op_status_out,
                "broadcast_id": broadcast_id,
                "ok": sent, "sent": sent, "failed": failed, "total": total,
                "summary": summary,
            }

        if row is None:
            # Строки рассылки нет — сопровождать нечего, и ждать вечно нельзя.
            return {
                "status": "failed",
                "broadcast_id": broadcast_id,
                "summary": "⚠️ Запись рассылки не найдена — сопровождение прервано",
            }

        if not broadcaster.is_running(broadcast_id):
            orphan_polls += 1
            if orphan_polls >= _BROADCAST_ORPHAN_POLLS:
                if restarted:
                    return {
                        "status": "partial" if sent else "failed",
                        "broadcast_id": broadcast_id,
                        "ok": sent, "sent": sent, "failed": failed, "total": total,
                        "summary": (f"⚠️ Рассылка оборвалась: доставлено {sent} из "
                                    f"{total}. Повторная отправка пропустит уже "
                                    f"доставленных."),
                    }
                log.warning(
                    "run_broadcast op=%s: задача рассылки %s исчезла на статусе %r "
                    "— поднимаю повторно (журнал доставок не даст задвоить)",
                    op_id, broadcast_id, status,
                )
                restarted = True
                orphan_polls = 0
                broadcaster.start(pool, None, broadcast_id, token, bot_id, text,
                                  None, user_ids, buttons, silent=silent)
        else:
            orphan_polls = 0

        await asyncio.sleep(_BROADCAST_POLL_S)


# R7: исполнители семейства «контент» живут в services/op_drivers/content.py;
# имена остаются доступны отсюда (реестр _DISPATCH, тесты, другие модули).
from services.op_drivers.content import (  # noqa: E402,F401  (после всех определений — циклический импорт)
    _NICHE_COOLDOWN_H,
    _NICHE_PER_ACCOUNT,
    _NICHE_REACTIONS,
    _exec_ai_comment,
    _exec_clone_adapt,
    _exec_content_clone,
    _exec_niche_growth_post,
    _exec_niche_presence,
    _exec_niche_scan,
    _growth_check_posts_due,
    _growth_claim_proven,
    _growth_proven_groups,
    _growth_record_outcome,
    _niche_recent_msg,
)


# R7: исполнители семейства «накрутка» живут в services/op_drivers/boost.py;
# имена остаются доступны отсюда (реестр _DISPATCH, тесты, другие модули).
from services.op_drivers.boost import (  # noqa: E402,F401  (после всех определений — циклический импорт)
    BOOST_SPREAD_MINUTES,
    _boost_gap_pause,
    _exec_boost_bot_starts,
    _exec_boost_reactions,
    _exec_boost_stories,
    _exec_boost_subscribers,
    _exec_boost_views,
    _record_boost_flood,
    boost_spread_minutes,
)


# R7: исполнители семейства «чистка аккаунта» живут в services/op_drivers/account_cleanup.py;
# имена остаются доступны отсюда (реестр _DISPATCH, тесты, другие модули).
from services.op_drivers.account_cleanup import (  # noqa: E402,F401  (после всех определений — циклический импорт)
    _cleaner_dry_summary,
    _cleaner_opts,
    _exec_delete_contacts,
    _exec_delete_private_dialogs,
    _exec_leave_all_chats,
    _exec_read_all_dialogs,
    _own_channel_ids,
)


# R7: исполнители семейства «разведка» живут в services/op_drivers/intel.py;
# имена остаются доступны отсюда (реестр _DISPATCH, тесты, другие модули).
from services.op_drivers.intel import (  # noqa: E402,F401  (после всех определений — циклический импорт)
    _entity_report_pages,
    _exec_ad_intel_scan,
    _exec_compliance_scan,
    _exec_entity_analysis,
    _exec_gift_scan,
    _exec_osint_search,
    _exec_parse_audience,
    _exec_phone_check,
    _exec_reg_check,
    _phone_target,
    _plain_text,
)


# R7: исполнители семейства «профиль и прогрев» живут в services/op_drivers/profile.py;
# имена остаются доступны отсюда (реестр _DISPATCH, тесты, другие модули).
from services.op_drivers.profile import (  # noqa: E402,F401  (после всех определений — циклический импорт)
    _exec_account_warmup,
    _exec_bulk_set_profile,
    _exec_bulk_update_profile,
    _remember_twofa,
    _restore_twofa_enc,
    _stored_twofa,
    _warmup_day_now,
)


# R7: исполнители семейства «жалобы» живут в services/op_drivers/reports.py;
# имена остаются доступны отсюда (реестр _DISPATCH, тесты, другие модули).
from services.op_drivers.reports import (  # noqa: E402,F401  (после всех определений — циклический импорт)
    _exec_mass_report,
    _exec_report_peer,
    _exec_strike,
)


# R7: исполнители семейства «самопиар» живут в services/op_drivers/promo.py;
# имена остаются доступны отсюда (реестр _DISPATCH, тесты, другие модули).
from services.op_drivers.promo import (  # noqa: E402,F401  (после всех определений — циклический импорт)
    _blast_final_status,
    _exec_self_promo_blast,
)


# R7: исполнители семейства «глобальное присутствие» живут в services/op_drivers/presence.py;
# имена остаются доступны отсюда (реестр _DISPATCH, тесты, другие модули).
from services.op_drivers.presence import (  # noqa: E402,F401  (после всех определений — циклический импорт)
    GP_BULK_ACTIONS,
    _GP_ASSET_LABEL,
    _STAGED_GEO_AMBIGUOUS,
    _claim_gp_target,
    _exec_global_presence_bot,
    _exec_global_presence_channel,
    _exec_gp_bulk_apply,
    _exec_promote_presence_pack,
    _exec_seed_presence_pack,
    _mark_gp_asset,
    _mark_staged_geo_request,
    _revive_abandoned_gp_targets,
)


# R7: исполнители семейства «каналы» живут в services/op_drivers/channels.py;
# имена остаются доступны отсюда (реестр _DISPATCH, тесты, другие модули).
from services.op_drivers.channels import (  # noqa: E402,F401  (после всех определений — циклический импорт)
    _CHAN_DESTRUCTIVE_OPS,
    _CHAN_EXEC_OPS,
    _STALE_PUBLICATION_TARGET,
    _chan_destructive_step,
    _channels_changed_after_queueing,
    _exec_bulk_chan_exec,
    _exec_bulk_create_channels,
    _exec_bulk_create_channels_multi,
    _exec_bulk_edit_channels,
    _exec_bulk_post_chans,
    _exec_bulk_post_to_channel,
    _exec_channel_add,
    _exec_channel_import_all,
    _exec_check_channel_rankings,
    _exec_pin_last_post,
    _exec_reclassify_channels,
    _forget_managed_channel,
    _record_stale_publication_target,
    _tg_blocked_channel_ids,
)


# R7: исполнители семейства «боты» живут в services/op_drivers/bots.py;
# имена остаются доступны отсюда (реестр _DISPATCH, тесты, другие модули).
from services.op_drivers.bots import (  # noqa: E402,F401  (после всех определений — циклический импорт)
    _BBE_FIELD_LABEL,
    _BP_FIELD_LABEL,
    _BP_KNOWN_ERRORS,
    _BP_METHOD_LABEL,
    _bbe_change,
    _bp_bot_label,
    _bp_diff,
    _bp_reason,
    _bp_short,
    _exec_bot_factory,
    _exec_bot_factory_multi,
    _exec_bulk_bot_edit,
    _exec_bulk_bot_profile,
    _exec_bulk_bot_profile_rollback,
    _exec_check_bot_geoban,
    _exec_connect_discovered_bots,
    _exec_enable_bot_settings_b2b,
    _exec_enable_bot_to_bot,
    _exec_scan_owned_bots,
)


# R7: исполнители семейства «рассылки и публикация» живут в services/op_drivers/broadcast.py;
# имена остаются доступны отсюда (реестр _DISPATCH, тесты, другие модули).
from services.op_drivers.broadcast import (  # noqa: E402,F401  (после всех определений — циклический импорт)
    _exec_bulk_dm_adhoc,
    _exec_dm_campaign,
    _exec_group_announce,
    _exec_mass_publish,
    _exec_network_broadcast,
    _exec_run_broadcast,
    _group_announces_today,
    group_announce_cap,
)
