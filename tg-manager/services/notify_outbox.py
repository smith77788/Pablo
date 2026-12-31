"""Очередь недоставленных уведомлений: отчёт владельцу доходит, даже если
Telegram не принял его с первых попыток.

ПОЧЕМУ. `db.notify_if_enabled` пробует отправить три раза за ~5 секунд. Сбой
сети, перегрузка Telegram или его лимит длиннее этого окна означали, что
уведомление пропадало НАВСЕГДА: анти-повтор отметку снимал, но повторять было
некому — итог операции событие однократное, второго повода сообщить о нём не
будет. Симптом из прода (21.11.2026): «отчёт об операции не доехал до
владельца — 21 раз(а)».

КАК. Временный сбой доставки кладёт сообщение сюда (`enqueue`), и вызывающий
считает его доставленным — ответственность за него теперь у очереди. Фоновый
цикл лидера (`run`) раз в `_TICK_S` берёт созревшие строки и шлёт их с
нарастающей паузой (`_BACKOFF_S`) до `_MAX_AGE_S`. Строки берутся под
`FOR UPDATE SKIP LOCKED` с одновременным сдвигом срока, поэтому два процесса
одну строку не возьмут, а упавший процесс отдаст свою через срок попытки.

Окончательная потеря (сутки повторов или сбой самой записи в очередь) — это
`infragram_notifications_undelivered_total`, то есть тревога владельцу
приходит, только когда отчёт действительно не дошёл, а не на каждый блип.

Цена: если процесс умрёт между ответом Telegram и удалением строки, отчёт
придёт дважды. Это осознанно — второй отчёт дешевле потерянного, а реального
действия здесь нет.
"""
from __future__ import annotations

import asyncio
import logging

from services.logger import log_exc_swallow

log = logging.getLogger(__name__)

_TICK_S = 30.0
_BATCH = 20
# Пауза перед попыткой номер N (после первой неудачи в notify_if_enabled).
_BACKOFF_S = (30, 60, 120, 300, 600, 1200, 1800, 3600)
# Дольше суток повторять незачем: отчёт устарел, а очередь не должна расти.
_MAX_AGE_S = 24 * 3600
# Строк на одного получателя. Больше — это уже не блип, а получатель, который
# недоступен долго; копить дальше значит завалить его, когда он вернётся.
_PER_USER_CAP = 200
# Сколько держим взятую строку, пока идёт отправка. Упавший процесс отдаёт её
# соседу через этот срок.
_CLAIM_S = 300
# После подтверждённой доставки повторяем только запись в БД, не отправку.
_ACK_RETRY_S = 0.075
# Один зависший HTTP-ответ не держит весь проход. Лимит включает запасной
# запрос с простым текстом. Даже 20 таймаутов укладываются в срок захвата.
_SEND_TIMEOUT_S = 10.0
# Разнос отправок ОДНОМУ получателю внутри прохода. Telegram держит ~1 сообщение
# в секунду на чат; слать весь батч подряд одному владельцу — снова упереться в
# лимит (429 → перенос → затяжка). Разные получатели паузой не разделяются.
_PER_USER_SEND_GAP_S = 1.1

_DELAYED_NOTE = "⏳ <i>Отчёт задержался: Telegram не принял его вовремя.</i>\n\n"
# Запланированные напоминания (lead_desk.schedule_reminder) ложатся в ту же
# очередь со сроком в будущем: доставка в срок — их смысл, а не задержка,
# поэтому подписи «Отчёт задержался» у них нет.
SCHEDULED_PREFS = frozenset({"lead_reminder", "op_started"})


def _metric(name: str, *, count: int = 1, **labels) -> None:
    try:
        from services import metrics as _m

        _m.inc(name, labels or None, count)
    except Exception:
        pass


def backoff_for(attempts: int) -> int:
    """Пауза перед следующей попыткой. ЧИСТАЯ."""
    i = max(0, int(attempts) - 1)
    return _BACKOFF_S[min(i, len(_BACKOFF_S) - 1)]


def waiting_words(d: dict) -> str:
    """Одна строка о задержанных отчётах. ЧИСТАЯ.

    Ждущие отчёты и сдавшаяся очередь — разные вещи: первое пройдёт само,
    второе значит, что отчёт потерян и его уже никто не принесёт.
    """
    n = int(d.get("waiting") or 0)
    if not n:
        return ""
    hours = int((d.get("oldest_age_s") or 0) // 3600)
    tail = (f" Самый старый ждёт {hours} ч — через "
            f"{int(d.get('give_up_hours') or 0)} ч попытки прекратятся."
            if hours else "")
    return (f"Отчётов ждёт отправки: {n}. Telegram не принял их сразу, "
            f"мы повторяем.{tail}")


async def waiting_for(pool, user_id: int) -> dict:
    """Сколько отчётов этого владельца ещё не доставлено. Только чтение.

    РАЗРЫВ. Очередь недоставленных отчётов работала молча: доставленные
    приходили, окончательно потерянные уходили в счётчик Prometheus, а
    ждущие не были видны НИГДЕ. Владелец, не получив отчёт об операции,
    не мог отличить «ещё летит» от «уже потерян».

    Текстов сообщений тут нет: на экран уходит только тема, время и причина
    последнего отказа.
    """
    uid = int(user_id)
    row = await pool.fetchrow(
        """SELECT COUNT(*) AS waiting,
                  MAX(EXTRACT(EPOCH FROM (now() - created_at))) AS oldest_age_s,
                  MIN(next_attempt_at) AS next_attempt_at,
                  MAX(attempts) AS attempts
             FROM notification_outbox WHERE user_id=$1""", uid)
    rows = await pool.fetch(
        """SELECT topic, project_title, attempts, last_error, created_at,
                  next_attempt_at
             FROM notification_outbox WHERE user_id=$1
            ORDER BY created_at LIMIT 10""", uid)
    out = {
        "waiting": int((row and row["waiting"]) or 0),
        "oldest_age_s": int(float((row and row["oldest_age_s"]) or 0)),
        "next_attempt_at": (row["next_attempt_at"].isoformat()
                            if row and row["next_attempt_at"] else None),
        "attempts": int((row and row["attempts"]) or 0),
        "give_up_hours": int(_MAX_AGE_S // 3600),
        "rows": [{
            "topic": r["topic"] or "",
            "project_title": r["project_title"] or "",
            "attempts": int(r["attempts"] or 0),
            "last_error": (r["last_error"] or "")[:200],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "next_attempt_at": (r["next_attempt_at"].isoformat()
                                if r["next_attempt_at"] else None),
        } for r in rows],
    }
    out["words"] = waiting_words(out)
    return out


def _markup_to_text(markup) -> "str | None":
    if markup is None:
        return None
    try:
        return markup.model_dump_json(exclude_none=True)
    except Exception:
        return None


def _markup_from_text(raw: "str | None"):
    if not raw:
        return None
    try:
        from aiogram.types import InlineKeyboardMarkup

        return InlineKeyboardMarkup.model_validate_json(raw)
    except Exception:
        return None


def _project_cols(project) -> tuple:
    """(project_key, project_title) для строки очереди. ЧИСТАЯ."""
    if isinstance(project, dict) and project.get("key") and project.get("title"):
        return str(project["key"])[:120], str(project["title"])[:100]
    return None, None


def _row_project(row) -> dict | None:
    try:
        key, title = row.get("project_key"), row.get("project_title")
    except Exception:
        return None
    return {"key": key, "title": title} if key and title else None


def _row_topic(row) -> str | None:
    try:
        return row.get("topic") or None
    except Exception:
        return None


async def enqueue(pool, user_id: int, pref: str, text: str, reply_markup=None,
                  *, error: str = "", delay_s: float = 0.0, project: dict | None = None,
                  topic: str | None = None) -> bool:
    """Положить недоставленное уведомление в очередь. True — легло.

    Никогда не бросает: зовётся на пути обработки сбоя доставки. False значит,
    что очередь его не взяла (база недоступна, или получателю и так копится
    слишком много), и вызывающий обязан считать уведомление потерянным.
    """
    if pool is None or not text:
        return False
    try:
        uid = int(user_id)
        async with pool.acquire() as conn, conn.transaction(isolation="read_committed"):
            # Сериализуем только постановки одному получателю. Второй запрос
            # видит свежий снимок после получения блокировки; блокировка
            # внутри самого INSERT не устранила бы гонку снимков.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                f"notification-outbox:{uid}",
            )
            row_id = await conn.fetchval(
                """INSERT INTO notification_outbox
                       (user_id, pref, text, reply_markup, last_error, next_attempt_at,
                        due_at, project_key, project_title, topic)
                   SELECT $1, $2, $3, $4, $5, now() + make_interval(secs => $6),
                          CASE WHEN $8 THEN now() + make_interval(secs => $6) END,
                          $9, $10, $11
                    WHERE (SELECT COUNT(*) FROM notification_outbox
                            WHERE user_id = $1) < $7
                   RETURNING id""",
                uid, str(pref or "")[:40], str(text),
                _markup_to_text(reply_markup), str(error or "")[:300],
                float(max(delay_s, backoff_for(1))), _PER_USER_CAP,
                # Отложенное (напоминание) живёт сутки от СРОКА, а не от
                # постановки: иначе «через 3 дня» после одного сбоя удалялось.
                bool(delay_s and float(delay_s) > 0),
                # Ветка проекта (services/notify_topics): повтор придёт туда же.
                *_project_cols(project), (str(topic)[:20] if topic else None))
    except Exception:
        log_exc_swallow(log, f"notify_outbox.enqueue user={user_id}")
        return False
    # BIGSERIAL начинается с 1: пусто или 0 — строка не легла.
    if not row_id:
        return False
    _metric("infragram_notifications_deferred_total", pref=str(pref or "")[:40])
    return True


async def _claim(pool) -> list:
    return await pool.fetch(
        """UPDATE notification_outbox o
              SET attempts = o.attempts + 1,
                  next_attempt_at = now() + make_interval(secs => $2)
            WHERE o.id IN (
                  SELECT id FROM notification_outbox
                   WHERE next_attempt_at <= now()
                   ORDER BY id
                   LIMIT $1
                   FOR UPDATE SKIP LOCKED)
           RETURNING o.id, o.user_id, o.pref, o.text, o.reply_markup,
                     o.attempts, o.project_key, o.project_title, o.topic,
                     EXTRACT(EPOCH FROM (now() - COALESCE(o.due_at, o.created_at))) AS age_s""",
        _BATCH, float(_CLAIM_S))


async def _send(bot, user_id: int, text: str, markup, *, late: bool = True,
                pool=None, pref: str = "", project: dict | None = None,
                topic: str | None = None) -> None:
    """Отправить; ошибка разметки/длины — простым текстом, как notify_if_enabled.

    С `pool` — в тему уведомлений владельца (services/notify_topics), если он
    их включил; без него и при выключенных темах — в личку, как раньше."""
    from database import db
    from services import notify_topics

    body = (_DELAYED_NOTE + text) if late else text
    target = (await notify_topics.target_for(pool, bot, user_id, pref, project=project,
                                             topic=topic)
              if pool is not None else notify_topics.Target(chat_id=int(user_id)))
    try:
        await notify_topics.send(pool, bot, user_id, pref, body, parse_mode="HTML",
                                 reply_markup=markup, target=target)
        return
    except Exception as exc:
        if not db._notify_failure_is_content_error(exc):
            raise
    plain = db._html_to_plain(body)
    if len(plain) > db._TG_MESSAGE_LIMIT:
        plain = plain[:db._TG_MESSAGE_LIMIT - 1].rstrip() + "…"
    await notify_topics.send(pool, bot, user_id, pref, plain, parse_mode=None,
                             reply_markup=markup, target=target)


async def deliver_once(pool, bot) -> int:
    """Один проход по созревшим строкам. Возвращает число доставленных."""
    from database import db

    if bot is None:
        return 0
    try:
        rows = await _claim(pool)
    except Exception:
        log_exc_swallow(log, "notify_outbox: очередь не прочиталась")
        return 0
    delivered = 0
    _last_to_user: dict[int, float] = {}  # когда в этом проходе слали этому uid
    retry_user_at: dict[int, float] = {}
    loop = asyncio.get_running_loop()
    claimed_ids = [int(row["id"]) for row in rows]
    for r in rows:
        rid, uid, pref = int(r["id"]), int(r["user_id"]), r["pref"] or ""
        attempt = int(r["attempts"])
        remaining = retry_user_at.get(uid, 0.0) - loop.time()
        if remaining > 0:
            # Telegram уже сообщил срок для этого получателя. Не расходуем на
            # соседнюю строку запрос; остальные чаты продолжаем. Не меняем
            # номер захвата: его монотонность защищает от запоздалых воркеров.
            try:
                await pool.execute(
                    "UPDATE notification_outbox "
                    "SET next_attempt_at = now() + make_interval(secs => $3) "
                    "WHERE id = $1 AND attempts = $2",
                    rid, attempt, remaining,
                )
            except Exception:
                log_exc_swallow(log, f"notify_outbox: срок ограничения для {rid} не записан")
            continue
        # Под лимит Telegram на чат: если этому владельцу только что слали в этом
        # же проходе, выдержим паузу — иначе весь его батч словит 429 и уедет в
        # перенос. На первого для uid паузы нет, разных uid не тормозим.
        _prev = _last_to_user.get(uid)
        if _prev is not None:
            _gap = _PER_USER_SEND_GAP_S - (asyncio.get_running_loop().time() - _prev)
            if _gap > 0:
                await asyncio.sleep(_gap)
        _last_to_user[uid] = asyncio.get_running_loop().time()
        try:
            async with asyncio.timeout(_SEND_TIMEOUT_S):
                await _send(bot, uid, r["text"], _markup_from_text(r["reply_markup"]),
                            late=pref not in SCHEDULED_PREFS, pool=pool, pref=pref,
                            project=_row_project(r), topic=_row_topic(r))
        except Exception as exc:
            permanent = (db._notify_failure_is_permanent(exc)
                         or db._notify_failure_is_content_error(exc))
            expired = float(r["age_s"] or 0) >= _MAX_AGE_S
            reason = str(exc) or type(exc).__name__
            retry_after = db._notify_retry_after(exc)
            if retry_after:
                wait_for_user = retry_after + 1
                retry_user_at[uid] = loop.time() + wait_for_user
                # Срок действует и на строки, не попавшие в этот пакет.
                # Чужие чаты не ждут, более поздние сроки не сдвигаются.
                # Для текущего пакета действует локальное отложение ниже
                # или проверка retry_user_at перед отправкой.
                try:
                    await pool.execute(
                        "UPDATE notification_outbox "
                        "SET next_attempt_at = now() + make_interval(secs => $3) "
                        "WHERE user_id = $1 AND id <> ALL($2::bigint[]) "
                        "AND next_attempt_at < now() + make_interval(secs => $3)",
                        uid, claimed_ids, wait_for_user,
                    )
                except Exception:
                    log_exc_swallow(log, f"notify_outbox: срок ограничения чата user={uid} не записан")
            if permanent or expired:
                if not await _drop(pool, rid, attempt):
                    continue
                if db._notify_failure_is_permanent(exc):
                    _metric("infragram_notifications_recipient_gone_total",
                            pref=pref[:40])
                else:
                    # Окончательная потеря: вот о ней владелец и должен узнать.
                    _metric("infragram_notifications_undelivered_total",
                            pref=pref[:40])
                    log.error(
                        "notify_outbox: НЕ ДОСТАВЛЕНО user=%s pref=%s после %s "
                        "попыток: %s", uid, pref, attempt, reason[:200])
                continue
            wait = max(backoff_for(attempt + 1), retry_after + 1 if retry_after else 0)
            try:
                await pool.execute(
                    "UPDATE notification_outbox "
                    "SET next_attempt_at = now() + make_interval(secs => $3), "
                    "    last_error = $4 WHERE id = $1 AND attempts = $2",
                    rid, attempt, float(wait), reason[:300])
            except Exception:
                # Срок захвата (_CLAIM_S) уже стоит — строка вернётся сама.
                log_exc_swallow(log, f"notify_outbox: срок повтора {rid} не записан")
            continue
        delivered += 1
        await _drop(pool, rid, attempt)
    if delivered:
        _metric("infragram_notifications_redelivered_total", count=delivered)
    return delivered


async def _drop(pool, rid: int, attempt: int) -> bool:
    """Завершить только свой захват: другой процесс мог уже повторить попытку."""
    for retry in (False, True):
        try:
            return await pool.execute(
                "DELETE FROM notification_outbox WHERE id = $1 AND attempts = $2",
                rid, attempt,
            ) == "DELETE 1"
        except Exception:
            if retry:
                # При устойчивом отказе строка вернётся после истечения
                # захвата. Посланное не считаем потерянным.
                log_exc_swallow(log, f"notify_outbox: строка {rid} не удалена")
                return False
            await asyncio.sleep(_ACK_RETRY_S)
    return False


async def run(pool, bot) -> None:
    """Фоновый цикл доставки. Сбой прохода не роняет цикл."""
    log.info("notify_outbox: доставка отложенных уведомлений (раз в %.0f с)", _TICK_S)
    while True:
        try:
            await deliver_once(pool, bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            log_exc_swallow(log, "notify_outbox.run")
        await asyncio.sleep(_TICK_S)
