"""Модель состояний операции — один источник правды.

Зачем отдельный модуль. Статусы операции были россыпью строковых литералов по
файлу op_worker.py и по хендлерам, и из-за этого жил класс ошибок, который
пользователь видел как ЛОЖЬ системы: операция, отработавшая 203 цели из 380 со
177 ошибками, закрывалась статусом `done` и уходила владельцу с зелёной
галочкой «✅ завершена». Формально исполнитель вернул сводку — значит `done`;
фактически работа не доведена. Тот же разрыв уже описан в
`services/operation_retry.py`: там пришлось ОТДЕЛЬНО восстанавливать правду по
счётчикам (done_items < total_items, err_cnt > 0), потому что самому статусу
верить было нельзя.

Здесь статус перестаёт врать: у недоведённой работы появляется собственное
терминальное состояние `partial`.

Жизненный цикл:

    pending ──> running ──┬──> done       все цели взяты
                          ├──> partial    часть целей взята, часть провалена
                          ├──> failed     не взято ничего
                          └──> cancelled  остановлена владельцем

    pending/running также могут вернуться в pending (повтор с backoff,
    отложенный запуск, сброс зависшей операции) — см. op_worker._maybe_requeue
    и _watchdog_stale.

Модуль намеренно без зависимостей (ни БД, ни сети, ни telethon): решение о
статусе — чистая функция от счётчиков, её можно вызвать и проверить где угодно.
"""

from __future__ import annotations

# ── Состояния ────────────────────────────────────────────────────────────────
PENDING = "pending"
RUNNING = "running"
DONE = "done"
PARTIAL = "partial"
FAILED = "failed"
CANCELLED = "cancelled"

# Reserved prefix written by cold restore; compare literally, not via SQL LIKE.
RESTORE_REVIEW_MESSAGE = "После восстановления повторы отключены: прежний исход неизвестен, нужна сверка."

def needs_restore_review(evidence: object) -> bool:
    return isinstance(evidence, str) and evidence.startswith(RESTORE_REVIEW_MESSAGE)

# Операция ещё живёт: её нельзя ни повторять, ни считать завершённой.
# paused/scheduled/waiting_approval — состояния ожидания, которые ставят
# отдельные подсистемы (пауза владельцем, отложенный старт, апрув).
IN_FLIGHT = frozenset({PENDING, RUNNING, "paused", "scheduled", "waiting_approval"})

# Операция закончилась: перезаписывать её статус исполнителю уже нельзя.
# `partial` обязан быть здесь — иначе частично выполненная операция выглядит
# для всех guard'ов `status NOT IN (...)` как живая и её статус затирается
# задним числом.
TERMINAL = frozenset({DONE, PARTIAL, FAILED, CANCELLED})

# Работа доведена полностью. Только это — безоговорочный успех.
SUCCESSFUL = frozenset({DONE})

# Работа НЕ доведена до конца. Это те исходы, которые осмысленно повторять и о
# которых осмысленно предупреждать владельца. `partial` обязан быть здесь: он
# появился как честное имя недоведённой работы, и читатели, фильтровавшие по
# одному `failed`, начали ТЕРЯТЬ именно операции с самым большим объёмом
# незакрытой работы — «повторить упавшие» молча их пропускал.
UNFINISHED = frozenset({PARTIAL, FAILED})

# Работа хотя бы частично выполнена: Telegram нас не отвергал целиком.
# Предохранитель (circuit breaker) и ML-пейсинг смотрят именно сюда: `partial` —
# не повод открывать цепь, реальные цели были взяты.
PRODUCTIVE = frozenset({DONE, PARTIAL})

# Состояния ожидания ставят отдельные подсистемы (пауза владельцем, отложенный
# старт, апрув). Они не часть основного жизненного цикла, но на экранах
# появляются наравне с остальными — без них статус рисовался знаком вопроса.
PAUSED = "paused"
SCHEDULED = "scheduled"
WAITING_APPROVAL = "waiting_approval"

ICONS: dict[str, str] = {
    PENDING: "⏳",
    RUNNING: "🔄",
    DONE: "✅",
    PARTIAL: "⚠️",
    FAILED: "❌",
    CANCELLED: "🚫",
    PAUSED: "⏸",
    SCHEDULED: "🕒",
    WAITING_APPROVAL: "🔐",
}

LABELS: dict[str, str] = {
    PENDING: "ожидает",
    RUNNING: "выполняется",
    DONE: "завершена",
    PARTIAL: "завершена частично",
    FAILED: "завершилась с ошибкой",
    CANCELLED: "отменена",
    PAUSED: "на паузе",
    SCHEDULED: "запустится позже",
    WAITING_APPROVAL: "ждёт подтверждения",
}


def normalize(status) -> str:
    """Привести статус к каноническому виду (строка, нижний регистр, без полей)."""
    return (str(status or "")).strip().lower()


def is_terminal(status) -> bool:
    """Операция завершена — любым исходом."""
    return normalize(status) in TERMINAL


def is_in_flight(status) -> bool:
    """Операция ещё в работе или ждёт своей очереди."""
    return normalize(status) in IN_FLIGHT


def is_productive(status) -> bool:
    """Исполнитель взял хотя бы одну цель (успех или частичный успех)."""
    return normalize(status) in PRODUCTIVE


def icon(status) -> str:
    return ICONS.get(normalize(status), "❓")


def label(status) -> str:
    return LABELS.get(normalize(status), normalize(status) or "неизвестно")


def sql_unfinished_list() -> str:
    """SQL-список недоведённых исходов: ('failed', 'partial').

    Для фильтров «что повторить» и «о чём предупредить». Пара к
    sql_terminal_list(): там «что уже нельзя трогать», здесь «что не доделано».
    """
    return "(" + ", ".join(f"'{s}'" for s in sorted(UNFINISHED)) + ")"


def sql_terminal_list() -> str:
    """Литерал списка терминальных статусов для SQL-guard'ов.

    Нужен, чтобы `status NOT IN (...)` больше нигде не выписывался руками:
    именно рукописные списки забывали про `partial` и затирали его задним числом.
    Порядок фиксирован — строка попадает в тексты запросов и в тесты.
    """
    return "('" + "','".join((DONE, PARTIAL, FAILED, CANCELLED)) + "')"


def sql_in_flight_list() -> str:
    """Литерал списка ЖИВЫХ статусов для SQL-guard'ов.

    Пара к `sql_terminal_list`. Рукописный список живых статусов забывает
    `paused` ровно так же, как рукописный список терминальных забывал
    `partial`: приостановленная операция выглядит «не живой», и её запросто
    сносит уборка. Порядок фиксирован — строка попадает в тексты запросов.
    """
    return "('" + "','".join(sorted(IN_FLIGHT)) + "')"


def _as_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def classify_final(
    handler_status=None,
    ok=0,
    failed=0,
    done_items=None,
    total_items=None,
) -> str:
    """Финальный статус операции по тому, что РЕАЛЬНО сделал исполнитель.

    Решение принимается по счётчикам, а не по слову исполнителя: `status`,
    который вернул обработчик, — это его намерение, а ok/failed — факт. Раньше
    приоритет был обратным, поэтому «я отработал» перевешивало «177 целей не
    взято».

    Аргументы:
        handler_status: что вернул исполнитель в result["status"] (может быть
            None — тогда судим только по счётчикам).
        ok:      сколько целей обработано успешно.
        failed:  сколько целей провалено.
        done_items / total_items: счётчики прогресса из operation_queue. Ловят
            случай, когда исполнитель остановился раньше времени и НЕ записал
            остаток в failed — снаружи это выглядело как честный `done` с
            недобранной целью.

    Исключение из «решают счётчики»: прямое `partial` исполнителя счётчиками
    НЕ затирается до `done`. Счётчик — факт о целях, а `partial` — факт о том,
    что прогон оборвался на полпути, и у этого факта счётчика может не быть
    вовсе (см. ветку ok=0 ниже). Опустить исход до `failed` счётчики по-прежнему
    могут.

    Возвращает один из DONE / PARTIAL / FAILED.
    """
    ok_n, failed_n = _as_int(ok), _as_int(failed)
    said = normalize(handler_status)

    # Отмена и повтор решаются выше по стеку — сюда они доходить не должны,
    # но если дошли, уважаем: затирать их счётчиками нельзя.
    if said in (CANCELLED, "requeue"):
        return said

    if ok_n > 0 and failed_n > 0:
        return PARTIAL

    if ok_n == 0:
        # Ни одной взятой цели. Провал — и когда цели падали (failed>0), и
        # когда исполнитель отказался до работы (ok=0, failed=0, status=failed):
        # «отказ до начала» отличает не статус, а то, что счётчики пусты, и эту
        # разницу разбирает уже вызывающий (предохранитель её не считает сбоем).
        if failed_n > 0 or said == FAILED:
            return FAILED
        if said == PARTIAL:
            # Исполнитель прямо сказал «работа была, но не доведена», и
            # счётчиков у него НЕТ — не потому, что он поленился, а потому, что
            # их некому было собрать: `contacts_sync`, снятая таймауту на 20-й
            # минуте, теряет результат `sync_all_accounts` целиком, хотя
            # контакты коммитились по одному и часть сохранена. Пустые счётчики
            # такой срыв не опровергают — они о нём молчат, и превращать это в
            # `done` значит докладывать владельцу успех там, где его не было.
            return PARTIAL
        # ok=0, failed=0 и исполнитель не жаловался: обслуживающая операция без
        # целей (нечего было делать) — это честное «выполнено».
        return DONE

    # ok > 0, failed == 0.
    if said == FAILED:
        # Исполнитель взял часть целей и оборвался (нет аккаунтов, флуд,
        # исчерпан лимит). Не `failed` — работа была; и не `done` — не доведена.
        return PARTIAL

    # Недобор по прогрессу: цель ставили на total_items, а дошли до done_items.
    # Именно этот случай закрывался зелёным `done` на 203 из 380.
    total_n, done_n = _as_int(total_items), _as_int(done_items)
    if total_n > 0 and done_n > 0 and done_n < total_n:
        return PARTIAL

    if said == PARTIAL:
        # Явный `partial` — такой же ФАКТ, как явный `failed`, который выше
        # уважается в обеих ветках. Асимметрия («failed» слышим, «partial»
        # теряем) была опасной ровно в одну сторону: недоведённая работа
        # закрывалась зелёным. Счётчики всё равно сильнее слова — они могут
        # опустить исход до `failed` (ok=0 при failed>0), но поднять его до
        # `done` вопреки прямому «частично» не может ничто.
        return PARTIAL

    return DONE


REVIVE_AFTER_RESTART = (
    "Процесс операций перезапустился, пока операция шла — она возвращена в "
    "очередь и запустится заново."
)
# Все варианты причины «флот занят» у исполнителей: «Все аккаунты заняты
# другой операцией…», «Аккаунт занят другой операцией…», «…свой аккаунт: N —
# он занят другой операцией…». Шаблон для SQL LIKE.
FLEET_WAIT_LIKE = "%занят% другой операцией%"
DISPATCH_ADMIT_RECHECK = "Допуск к исполнению не подтверждён: ожидается повторная проверка"
REQUEUE_ON_SHUTDOWN = (
    "Сервис перезапускался — операция продолжится автоматически с места "
    "остановки (уже сделанное не повторится)"
)


def sql_error_reason(alias: str = "") -> str:
    """SQL-выражение «почему операция не идёт» — по ОБЕИМ колонкам причины.

    У operation_queue их две, и пишут в них разные пути:

      * `error_msg` — терминальный провал: исполнитель вернул отказ, тип
        операции неизвестен, сторож признал операцию ядовитой;
      * `last_error` — почему операция ЖДЁТ: отложена флуд-паузой Telegram,
        поставлена на повторную попытку после ошибки, возвращена в очередь
        при рестарте воркера.

    Читатели разошлись: мини-апп брал только `error_msg`, бот — только
    `last_error`. Из-за этого каждая поверхность была слепа ровно на половину
    причин. В мини-аппе операция, отложенная на час по требованию Telegram,
    выглядела как «ожидает» без единого слова объяснения — а именно про этот
    случай код флуд-паузы прямо пишет, что молчание обходится дороже
    сообщения: владелец начинает отменять и запускать заново, добирая новых
    ограничений. В боте зеркально: у провалившейся операции причина лежала в
    `error_msg`, а экран деталей её не показывал.

    Порядок в COALESCE: сначала терминальная причина, затем причина ожидания,
    затем `reason` из result (старые «мягкие» провалы писали его туда, а не в
    колонку). Пустая строка причиной не считается.

    АКТИВНО идущая операция (status='running') причины НЕ показывает вовсе:
    она не ждёт и не провалилась — она идёт. Иначе прошлая попытка, ушедшая в
    повтор, оставляла свой таймаут/ошибку в `last_error` (а _maybe_retry_op
    пишет именно туда) или в `result.reason`, и после того как поллер снова
    запускал операцию, экран деталей показывал «Ошибка» ПОВЕРХ статуса
    «Работает» — прямое противоречие, которое владельца пугало. Причина
    ОЖИДАНИЯ (last_error: флуд-пауза, «продолжим завтра») остаётся видимой,
    пока операция ещё 'pending' и реально ждёт, — её и ради неё писали.

    После завершения известные сообщения о возврате в очередь при рестарте
    больше не описывают состояние операции. У отменённой операции причина
    ожидания тоже уже не является причиной остановки; оставляем только
    явно записанную терминальную причину и причину из результата.

    Так же и причина ожидания флота («Все аккаунты заняты другой операцией»).
    Её пишет каждый возврат в очередь, и никто не стирает, когда операция
    потом получает аккаунты и работает. Операция #987 (06.12.2026) дождалась
    аккаунтов, создала канал, была отменена — и экран показывал «Ошибка: Все
    аккаунты заняты другой операцией» под итогом «Отменено. Создано: 1».
    Если ожидание и правда кончилось провалом, причину несёт `error_msg`
    (его пишет `op_worker._finish_fleet_starved_op`), поэтому здесь она не
    теряется.

    `alias` — префикс таблицы вместе с точкой, например "oq.".
    """
    a = alias or ""
    return (
        f"CASE WHEN {a}status = 'running' THEN NULL ELSE "
        f"COALESCE(NULLIF({a}error_msg, ''), "
        f"NULLIF(CASE WHEN {a}status = 'cancelled' OR ({a}status IN {sql_terminal_list()} "
        f"AND ({a}last_error IN ('{REVIVE_AFTER_RESTART}', '{REQUEUE_ON_SHUTDOWN}', '{DISPATCH_ADMIT_RECHECK}') "
        f"OR {a}last_error LIKE '{FLEET_WAIT_LIKE}')) "
        f"THEN NULL ELSE {a}last_error END, ''), "
        f"{a}result->>'reason') END"
    )


def stop_requested(row) -> bool:
    """Строка очереди требует остановить работу? Отсутствие строки — требует.

    ОДНА ДВЕРЬ НА ВСЕХ. Решение «пора ли исполнителю остановиться» читали три
    независимых места: `op_worker._is_cancelled`, `strike_engine` и
    `dm_engine`. Первое умело отличать удалённую операцию от отменённой, два
    других — нет, и писали условие так:

        if row and row["status"] == "cancelled":   # удалённую НЕ замечает

    Для удалённой операции `fetchrow` отдаёт `None`, условие выходит ложным, и
    прогон продолжается. Это ровно та жалоба, из-за которой проверку в
    op_worker когда-то и починили («исполняются давно удалённые/отменённые
    операции»), только в двух самых дорогих местах: strike бьёт жалобами с
    живых аккаунтов, DM-кампания пишет РЕАЛЬНЫМ людям. Удаление — такое же
    однозначное «стоп», как кнопка отмены: владелец убрал операцию из списка и
    считает, что её больше нет.

    Нечитаемая строка (не словарь, нет колонки) стопом НЕ считается: рвать
    живую работу из-за сбоя собственного зрения опаснее, чем разок не заметить
    отмену — её заметит следующая проверка. Транзиентную ошибку БД ловит
    вызывающий: у него есть и прошлый ответ, и право его переспросить.
    """
    if row is None:
        return True
    try:
        status = row["status"]
    except (KeyError, TypeError, IndexError):
        return False
    return normalize(status) == CANCELLED


# ── Жизненный цикл для экранов: что СЕЙЧАС происходит с операцией ───────────
#
# Статус строки — это сигнал исполнителю, а не ответ владельцу. Отмена ставит
# 'cancelled' СРАЗУ (её читает каждый цикл реальных действий), но исполнитель
# в этот момент ещё может доделывать текущее действие; итог «успело N» он
# пишет в `result`, когда остановился. Показывать «Остановлена» по одному
# статусу — значит обещать остановку раньше, чем она случилась. Пауза
# зеркально: `pause_requested` у идущей операции — намерение, 'paused' пишет
# исполнитель, когда реально встал.
#
# Поэтому экран читает ОДНУ функцию, а не угадывает по колонкам:
#
#   running   — идёт;                       status='running'
#   pausing   — пауза запрошена, ждём;      status='running' AND pause_requested
#   paused    — приостановлена;             status='paused'
#   waiting   — ждёт очереди/времени/флота; pending | scheduled
#   needs_review — ждёт одобрения владельца; waiting_approval
#   stopping  — остановка запрошена, ждём;  status='cancelled' AND result IS NULL
#   stopped   — остановлена (подтверждено); status='cancelled' AND result есть
#   done | partial | failed                 — как статус
#
# `stopping` не вечен: если исполнитель умер, не ответив, задачу снимает
# op_worker._enforce_owner_stops (через _CANCEL_HARD_STOP_S), а итог по журналу
# дописывает op_worker._watchdog_cancelled_orphans.

# Типы, у которых работа живёт в отдельных задачах рассылки: пауза на ходу к
# ним не применяется, только на конце прохода (op_worker._enforce_owner_stops).
PAUSE_AT_PASS_END_OPS = frozenset({"run_broadcast", "network_broadcast"})

LIFECYCLE_LABELS: dict[str, str] = {
    "running": "Выполняется",
    "pausing": "Приостанавливается",
    "paused": "Приостановлена",
    "waiting": "Ожидает",
    "needs_review": "Нужна проверка",
    "stopping": "Остановка запрошена — ждём завершения текущих действий",
    "stopped": "Остановлена",
    "done": "Завершена",
    "partial": "Частичный результат",
    "failed": "Завершилась ошибкой",
}


def _row_get(row, key):
    try:
        return row[key]
    except (KeyError, TypeError, IndexError):
        return None


def lifecycle_state(row) -> str:
    """Код состояния жизненного цикла по строке operation_queue.

    Нужны колонки `status`, `pause_requested` и `result` (отсутствующие
    считаются пустыми — тогда отмена читается как «остановка запрошена», то
    есть в сторону осторожности: экран не обещает остановку, которой не видел).
    """
    st = normalize(_row_get(row, "status"))
    if st == CANCELLED:
        res = _row_get(row, "result")
        if res is None or (isinstance(res, str) and res.strip() in ("", "null")):
            return "stopping"
        return "stopped"
    if st == RUNNING:
        return "pausing" if _row_get(row, "pause_requested") else "running"
    if st == PAUSED:
        return "paused"
    if st in (PENDING, SCHEDULED):
        return "waiting"
    if st == WAITING_APPROVAL:
        return "needs_review"
    if st in (DONE, PARTIAL, FAILED):
        return st
    return "waiting"


def lifecycle_label(row) -> str:
    return LIFECYCLE_LABELS[lifecycle_state(row)]


def sql_lifecycle(alias: str = "") -> str:
    """То же решение, что `lifecycle_state`, но SQL-выражением — для списков,
    где строк много и разбирать их в Python незачем. `alias` — "oq." и т.п.
    Две реализации сверяет tests/test_cancel_lifecycle_contract.py."""
    a = alias or ""
    return (
        f"CASE WHEN {a}status = 'cancelled' THEN "
        f"  CASE WHEN {a}result IS NULL OR {a}result = 'null'::jsonb "
        f"       THEN 'stopping' ELSE 'stopped' END "
        f"WHEN {a}status = 'running' THEN "
        f"  CASE WHEN COALESCE({a}pause_requested, FALSE) "
        f"       THEN 'pausing' ELSE 'running' END "
        f"WHEN {a}status = 'paused' THEN 'paused' "
        f"WHEN {a}status = 'waiting_approval' THEN 'needs_review' "
        f"WHEN {a}status IN ('done', 'partial', 'failed') THEN {a}status "
        f"ELSE 'waiting' END"
    )


# ── Честные счётчики по целям ───────────────────────────────────────────────
#
# Журнал операции (operation_log) — это СОБЫТИЯ, а не цели: у цели бывает
# несколько строк (попытка, повтор, «запрос подготовлен» и итог). Счётчики по
# строкам журнала складывали одну цель дважды, а цели, до которых очередь не
# дошла, не показывали вовсе — ни «ожидают», ни «отменены до выполнения».
# Здесь цель считается ОДИН раз, по последнему событию, и каждая попадает
# ровно в одно состояние. Необработанная цель — не ошибка, а принятый запрос
# без ответа — не подтверждённый результат.

TARGET_STATES: tuple[tuple[str, str], ...] = (
    ("waiting", "Ожидают"),
    ("running", "Выполняются"),
    ("done", "Выполнены"),
    ("deferred", "Отложены"),
    ("failed", "Ошибка"),
    ("needs_check", "Нужна сверка"),
    ("skipped", "Пропущены"),
    ("stop_pending", "Остановка не подтверждена"),
    ("cancelled", "Отменены до выполнения"),
    ("other", "Другой исход"),
    ("unlogged", "Обработаны без записи по цели"),
    ("untouched", "Не обработаны"),
)
TARGET_STATE_LABELS: dict[str, str] = dict(TARGET_STATES)

# Статусы событий, по которым ручка журнала умеет отбирать строки
# (mini_app_operations.operation_log). Счётчик с другим статусом журнал
# отфильтровать не сможет — тогда нажатие показывает весь журнал.
LOG_FILTERS = frozenset({"ok", "fail", "failed", "error", "skip", "skipped", "started"})

# Последний статус события цели → состояние цели (без учёта статуса операции).
_LOG_TO_TARGET: dict[str, str] = {
    "ok": "done", "success": "done", "sent": "done", "done": "done",
    "error": "failed", "fail": "failed", "failed": "failed", "timeout": "failed",
    "skip": "skipped", "skipped": "skipped",
    "retry": "deferred", "flood": "deferred", "deferred": "deferred",
    "started": "running",
    "reconcile": "needs_check", "partial": "needs_check",
}
# Пояснения в журнале, а не исход цели: в счётчики целей не идут.
_LOG_NOT_OUTCOME = frozenset({"info"})


def log_statuses_for_target_states(*states: str) -> tuple[str, ...]:
    """Исходные статусы журнала для выбранных состояний целей."""
    return tuple(raw for raw, state in _LOG_TO_TARGET.items() if state in states)

def target_breakdown(latest_counts, total_items, status, done_items=0, *, lifecycle=None) -> dict:
    """Непересекающиеся счётчики целей операции.

    `latest_counts` — {статус последнего события цели: число целей} (одна цель
    — одно последнее событие). `total_items` — сколько целей допущено к
    выполнению. `status` — статус операции: от него зависит, чем считать цели
    без итога. `lifecycle` отличает запрос остановки от её подтверждения.
    `done_items` — сколько целей исполнитель назвал обработанными: у части
    операций журнал пишет не каждую цель, и без этой
    поправки обработанные, но не записанные цели выглядели бы «не
    обработанными». Возвращает {"total", "seen", "states": [{key,label,n,filter}]};
    в `states` только ненулевые состояния, в порядке TARGET_STATES.
    `filter` — статус события, по которому журнал покажет именно эти цели;
    пустой, если цели состояния собраны из разных статусов или их нет в
    журнале вовсе (ожидают, отменены до выполнения).
    """
    st = normalize(status)
    in_flight = st in IN_FLIGHT
    n: dict[str, int] = {k: 0 for k, _ in TARGET_STATES}
    raws: dict[str, set] = {k: set() for k, _ in TARGET_STATES}
    seen = 0
    for raw, cnt in dict(latest_counts or {}).items():
        c = _as_int(cnt)
        if c <= 0 or normalize(raw) in _LOG_NOT_OUTCOME:
            continue
        seen += c
        # Незнакомый исход не выдаём ни за успех, ни за ошибку.
        key = _LOG_TO_TARGET.get(normalize(raw), "other")
        if key == "running" and not in_flight:
            # Запрос ушёл, ответа нет, а операция закончилась: исход не
            # известен. Это не успех и не ошибка — его надо сверить, а не
            # слепо повторять.
            key = "needs_check"
        n[key] += c
        raws[key].add(normalize(raw))
    total = max(_as_int(total_items), seen)
    processed = max(seen, min(_as_int(done_items), total))
    n["unlogged"] = processed - seen
    rest = total - processed
    if rest > 0:
        if in_flight:
            n["waiting"] += rest
        elif st == CANCELLED:
            n["stop_pending" if lifecycle == "stopping" else "cancelled"] += rest
        else:
            n["untouched"] += rest
    states = [
        {"key": k, "label": lbl, "n": n[k],
         "filter": (next(iter(raws[k]))
                    if len(raws[k]) == 1 and raws[k] <= LOG_FILTERS else "")}
        for k, lbl in TARGET_STATES if n[k] > 0
    ]
    return {"total": total, "seen": seen, "states": states}
