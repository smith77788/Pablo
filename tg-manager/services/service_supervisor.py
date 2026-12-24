"""Присмотр за фоновым циклом: перезапуск после падения — и НИКОГДА вхолостую.

ПОЧЕМУ ЭТО ОТДЕЛЬНЫЙ МОДУЛЬ. Присмотр жил вложенной функцией внутри `main()` и
был поэтому непроверяем: тест не может вызвать функцию, объявленную внутри
корутины запуска процесса. Ровно в этом месте и пряталась авария, которую
описывает следующий абзац.

ЧТО ЛОМАЛОСЬ. Присмотр выглядел так:

    while True:
        try:
            await fn(*args)
        except Exception:
            ... sleep(30)

Все фоновые сервисы — бесконечные циклы, поэтому `fn` не возвращается никогда, и
ветки «вернулся штатно» как будто не существует. Но три сервиса возвращаются
СРАЗУ и СИНХРОННО, если выключены настройкой:

    db_backup.run_backup_loop    — DB_BACKUP_ENABLED=0 или не задан чат назначения
    account_rehab.run_rehab_loop — INFRAGRAM_DISABLE_REHAB
    payment_webhook.run          — сервер, который вообще может завершиться

Возврат без единого `await` означает, что корутина не отдала управление циклу
событий. `while True` тут же вызывает её снова — и снова, и снова, не уступая
никому. Это не «лишний перезапуск», это ЗАВИСАНИЕ ВСЕГО ПРОЦЕССА: вместе с
выключенным бэкапом встают бот, HTTP-API, мини-апп и воркер операций. То есть
штатный выключатель одной второстепенной подсистемы убивал продукт целиком.

ЧТО ТЕПЕРЬ. Штатный возврат — это решение сервиса («я выключен» или «я
закончил»), а не сбой. Для фонового цикла присмотр на этом прекращается: снова
звать того, кто только что сказал «мне нечего делать», бессмысленно. Для
сетевого сервиса (`restart_on_return=True`) перезапуск осмыслен, но идёт через
ту же паузу, что и после падения, — вхолостую не крутимся никогда.
"""

from __future__ import annotations

import asyncio
import logging

from services.platform_alert import Alerter, esc, safe_alert

log = logging.getLogger(__name__)


class _LeaderAdmissionLost(Exception):
    """A leader-only service was not entered; the wrapper waits for leadership."""


async def supervise(
    name: str,
    fn,
    *args,
    restart_delay: float = 30.0,
    start_delay: float = 0.0,
    restart_on_return: bool = False,
    alert: Alerter | None = None,
) -> None:
    """Держать фоновый сервис живым, перезапуская его после падений.

    fn(*args) вызывается заново на каждый перезапуск — корутину нельзя
    переиспользовать, повторный await по уже завершённой бросает RuntimeError.

    Аргументы:
        name             — имя для логов.
        restart_delay    — пауза перед перезапуском после падения (и после
                           штатного возврата, если он разрешён).
        start_delay      — пауза перед первым запуском (разнос стартов, чтобы
                           сервисы не били в БД одновременно).
        restart_on_return— перезапускать ли после ШТАТНОГО возврата. False для
                           фоновых циклов (вернулся значит выключен), True для
                           сетевых сервисов, которым положено подниматься снова.
        alert            — оповещение админов (`platform_alert.make_alerter`).
                           Падение и неожиданный возврат сетевого сервиса
                           сообщаются админу, а не только пишутся в лог (D27);
                           повтор по одному сервису — не чаще раза в час.

    Отмена (CancelledError) пробрасывается: остановка процесса — не сбой.
    """
    # Имя на самой задаче: без него в логе видно только «Task-37», и сообщение
    # об упавшей фоновой задаче не говорит, КАКОЙ сервис отвалился.
    try:
        _task = asyncio.current_task()
        if _task is not None:
            _task.set_name(f"svc:{name}")
    except Exception:
        pass
    if start_delay > 0:
        await asyncio.sleep(start_delay)
    await _supervise_loop(name, fn, args, restart_delay,
                          restart_on_return, alert)


async def _supervise_loop(name, fn, args, restart_delay, restart_on_return,
                          alert) -> None:
    crashes = 0
    stall_restarts = 0
    supervisor = asyncio.current_task()
    while True:
        prior_cancels = supervisor.cancelling() if supervisor is not None else 0
        # Проход идёт в ДОЧЕРНЕЙ задаче, а не прямым await: тогда сторож
        # зависаний может снять ТОЛЬКО повисший проход (child.cancel()), не
        # трогая сам присмотр, — и присмотр поднимет сервис заново. Осматривает
        # сторож именно эту дочернюю задачу (её цепочка ожидания ведёт в
        # реальное место зависания), поэтому в _RUNNING кладём её.
        # Имя сервиса на самой задаче прохода (её осматривает сторож и видит
        # лог): без него в логе — безликий «Task-37». Та же метка svc:<name>,
        # что раньше несла обёртка.
        child = asyncio.create_task(fn(*args), name=f"svc:{name}")
        _RUNNING[name] = child
        try:
            try:
                await child
            finally:
                # A retiring pass has no authority over a replacement that
                # registered under the same name while this task was awaiting.
                requested = _RESTART_REQUESTED.pop(child, False)
                if _RUNNING.get(name) is child:
                    _RUNNING.pop(name, None)
        except _LeaderAdmissionLost:
            raise
        except asyncio.CancelledError:
            # Два источника отмены. Процесс останавливается — гасят НАС
            # (обёртку), current_task().cancelling()>0: это не сбой, пробрасываем.
            # Сторож же гасит только child, обёртку не трогает, и перед этим
            # ставит флаг: это запрос на перезапуск зависшего прохода.
            self_cancelling = False
            try:
                _ct = asyncio.current_task()
                self_cancelling = bool(_ct is not None and _ct.cancelling())
            except Exception:
                pass
            if self_cancelling or not requested:
                if not child.done():
                    child.cancel()
                raise
            stall_restarts += 1
            log.warning(
                "Сервис %s перезапущен сторожем после зависания "
                "(таких перезапусков с запуска процесса: %d) — "
                "следующий запуск через %.0fс",
                name, stall_restarts, restart_delay)
            await safe_alert(
                alert, f"svc-restart:{name}",
                f"🔄 <b>Фоновый сервис перезапущен после зависания:</b> "
                f"<code>{esc(name)}</code>\n"
                f"Повисший проход снят автоматически, ручной рестарт не нужен. "
                f"Перезапусков после зависаний: {stall_restarts}.")
            await asyncio.sleep(restart_delay)
            continue
        except Exception as e:
            if supervisor is not None and supervisor.cancelling() > prior_cancels:
                # A cleanup error must not turn owner shutdown into a restart.
                raise asyncio.CancelledError() from e
            log.error(
                "Сервис %s упал: %s — перезапуск через %.0fс",
                name, e, restart_delay, exc_info=True,
            )
            crashes += 1
            await safe_alert(
                alert, f"svc-crash:{name}",
                f"⚠️ <b>Фоновый сервис упал:</b> <code>{esc(name)}</code>\n"
                f"{esc(type(e).__name__)}: {esc(e)}\n"
                f"Перезапуск через {restart_delay:.0f}с. "
                f"Падений с запуска процесса: {crashes}.",
            )
            await asyncio.sleep(restart_delay)
            continue

        if supervisor is not None and supervisor.cancelling() > prior_cancels:
            # await child can return normally if the child caught cancellation.
            raise asyncio.CancelledError()
        # Сюда попадаем ТОЛЬКО при штатном возврате. Раньше этой ветки не было,
        # и управление уходило прямо в начало while — без единого await, то есть
        # без шанса для цикла событий выполнить хоть что-то ещё.
        if not restart_on_return:
            log.info(
                "Сервис %s завершился штатно (обычно это «выключен настройкой») "
                "— присмотр прекращён, перезапускать нечего",
                name,
            )
            return
        log.warning(
            "Сервис %s завершился штатно, хотя должен работать постоянно — "
            "перезапуск через %.0fс", name, restart_delay,
        )
        await safe_alert(
            alert, f"svc-returned:{name}",
            f"⚠️ <b>Сервис остановился сам:</b> <code>{esc(name)}</code>\n"
            f"Он должен работать постоянно. Перезапуск через {restart_delay:.0f}с.",
        )
        await asyncio.sleep(restart_delay)


# ── Сторож зависших проходов ──────────────────────────────────────────────────
#
# ЗАЧЕМ. Присмотр выше лечит ПАДЕНИЕ сервиса: исключение → перезапуск и
# оповещение. Но сервис может не упасть, а ПОВИСНУТЬ: ожидание без потолка
# (полуоткрытый сокет, блокировка, ответ, которого не будет). Снаружи это
# неотличимо от «работает»: задача жива, исключения нет, в логе тишина, а
# рассылки не уходят и операции не берутся — пока владелец не заметит сам.
#
# КАК. Каждый присматриваемый сервис регистрируется по имени. Раз в минуту
# сторож смотрит, чего ждёт его задача (`_fut_waiter` — объект, на котором она
# сейчас стоит). Нормальный цикл в простое ждёт `asyncio.sleep`, события или
# очереди — это не зависание. Проход, который работает, ждёт каждый раз НОВЫЙ
# объект (следующий запрос, следующая отправка). Зависание — это ОДИН И ТОТ ЖЕ
# объект ожидания дольше `stall_after`: проход стоит на одном месте. Тогда —
# метрика, предупреждение в лог со стеком ожидания (только места в коде, без
# значений) и оповещение админу, один раз на зависание. А дольше `restart_after`
# сторож ещё и СНИМАЕТ повисший проход на перезапуск (request_restart →
# child.cancel()), и присмотр поднимает сервис заново — ручной рестарт, которого
# требовал зависший drift_detector, больше не нужен.

_RUNNING: dict[str, asyncio.Task] = {}
# Отметка относится к дочерней задаче, а не к имени сервиса:
# два последовательных прохода не могут поглотить отметки друг друга.
_RESTART_REQUESTED: dict[asyncio.Task, bool] = {}

STALLED_SECONDS = "infragram_service_stalled_seconds"
STALLS_TOTAL = "infragram_service_stalls_total"
RESTARTS_TOTAL = "infragram_service_restarts_total"


def request_restart(name: str) -> bool:
    """Снять повисший проход сервиса на перезапуск: пометить и отменить child.

    Возвращает True, если живой проход ещё не останавливается. Сам перезапуск
    делает _supervise_loop, поймав CancelledError дочерней задачи.
    """
    child = _RUNNING.get(name)
    # A second cancellation can interrupt the first request's cleanup.
    if child is None or child.done() or child.cancelling():
        return False
    _RESTART_REQUESTED[child] = True
    child.cancel()
    return True

# Ожидания простоя: внутри них цикл «спит по плану», а не висит. wait_for —
# ожидание с потолком: оно закончится само, зависанием не считается.
_IDLE_AWAITS = {
    ("tasks.py", "sleep"), ("tasks.py", "wait_for"),
    ("locks.py", "wait"), ("queues.py", "get"),
    ("timeouts.py", "__aexit__"),
}


def _await_chain(task: asyncio.Task) -> list[tuple[str, str, int]]:
    """Цепочка ожидания задачи: (файл, функция, строка) от внешней к внутренней."""
    out: list[tuple[str, str, int]] = []
    c = task.get_coro()
    for _ in range(64):
        if c is None:
            break
        fr = getattr(c, "cr_frame", None) or getattr(c, "gi_frame", None)
        if fr is None:
            break
        out.append((fr.f_code.co_filename, fr.f_code.co_name, fr.f_lineno))
        c = getattr(c, "cr_await", None) or getattr(c, "gi_yieldfrom", None)
    return out


def _is_idle(task: asyncio.Task, chain) -> bool:
    import os as _os
    waiter = getattr(task, "_fut_waiter", None)
    if waiter is None:
        return True       # задача выполняется прямо сейчас (CPU — забота loop_lag)
    if type(waiter).__name__ == "_GatheringFuture":
        # Сервис, собранный из нескольких вечных циклов через gather, ждёт их
        # всю жизнь — это его штатное состояние, а не зависание.
        return True
    asyncio_dir = _os.path.dirname(asyncio.__file__)
    for fname, func, _ln in chain:
        if _os.path.dirname(fname) == asyncio_dir and \
                (_os.path.basename(fname), func) in _IDLE_AWAITS:
            return True
    return False


def _same_wait(saved: tuple[asyncio.Task, object] | None,
               task: asyncio.Task, waiter: object) -> bool:
    return saved is not None and saved[0] is task and saved[1] is waiter


class StallWatch:
    """Состояние сторожа: что и с какого момента ждёт каждый сервис."""

    def __init__(self, stall_after: float, alert: Alerter | None = None,
                 restart_after: float | None = None):
        self.stall_after = stall_after
        self.alert = alert
        # restart_after=None — сторож только сообщает (старое поведение). Со
        # значением он ещё и снимает повисший проход на перезапуск, когда тот
        # стоит дольше порога: ручной рестарт больше не нужен.
        self.restart_after = restart_after
        self._seen: dict[str, tuple[tuple[asyncio.Task, object], float]] = {}
        self._reported: dict[str, tuple[asyncio.Task, object]] = {}
        self._restarted: dict[str, tuple[asyncio.Task, object]] = {}

    async def check_once(self, now: float | None = None) -> list[str]:
        """Один осмотр. Возвращает имена сервисов, о зависании которых сообщено."""
        import time as _time

        from services import metrics as _m

        now = _time.monotonic() if now is None else now
        reported: list[str] = []
        # A supervisor normally removes its child before the next sample. Do
        # not leave an old stall age looking like an active incident.
        for name in self._seen.keys() - _RUNNING.keys():
            self._seen.pop(name, None)
            _m.gauge(STALLED_SECONDS, 0.0, {"service": name})
        # Do not retain completed children in the deduplication maps.
        for marks in (self._reported, self._restarted):
            for name, (child, _waiter) in list(marks.items()):
                if _RUNNING.get(name) is not child or child.done():
                    marks.pop(name, None)
        for name, task in list(_RUNNING.items()):
            # An earlier alert can yield while a later service is replaced.
            # Ignore snapshots that no longer name this exact child.
            if _RUNNING.get(name) is not task:
                continue
            if task.done():
                if _RUNNING.get(name) is task:
                    _RUNNING.pop(name, None)
                    self._seen.pop(name, None)
                    _m.gauge(STALLED_SECONDS, 0.0, {"service": name})
                continue
            chain = _await_chain(task)
            if _is_idle(task, chain):
                self._seen.pop(name, None)
                _m.gauge(STALLED_SECONDS, 0.0, {"service": name})
                continue
            waiter = getattr(task, "_fut_waiter", None)
            # A replacement can await the same Future. Stall age and
            # deduplication belong to the specific child plus its wait.
            stamp = (task, waiter)
            prev = self._seen.get(name)
            if prev is None or not _same_wait(prev[0], task, waiter):
                self._seen[name] = (stamp, now)
                _m.gauge(STALLED_SECONDS, 0.0, {"service": name})
                continue
            age = now - prev[1]
            _m.gauge(STALLED_SECONDS, age, {"service": name})

            # Авто-перезапуск: как только проход стоит дольше restart_after,
            # снимаем его и даём присмотру поднять сервис заново — один раз на
            # это зависание. Ручной рестарт, которого требовал drift_detector,
            # больше не нужен.
            will_restart = False
            if (self.restart_after is not None and age >= self.restart_after
                    and not _same_wait(self._restarted.get(name), task, waiter)):
                if request_restart(name):
                    self._restarted[name] = stamp
                    _m.inc(RESTARTS_TOTAL, {"service": name})
                    will_restart = True
                    log.warning(
                        "Сервис %s стоит %.0f мин — сторож снимает повисший "
                        "проход на перезапуск", name, age / 60)

            if age < self.stall_after or _same_wait(self._reported.get(name), task, waiter):
                continue
            self._reported[name] = stamp
            _m.inc(STALLS_TOTAL, {"service": name})
            where = "\n".join(f"  {f}:{ln} в {fn}" for f, fn, ln in chain[-6:])
            log.warning(
                "Сервис %s стоит на одном ожидании уже %.0f мин — проход "
                "повис, сервис жив, но не работает. Ждёт здесь:\n%s",
                name, age / 60, where)
            last = chain[-1] if chain else ("?", "?", 0)
            import os as _os
            if will_restart:
                tail = "Снимаю повисший проход на перезапуск автоматически."
            elif task.cancelling():
                tail = "Проход уже останавливается. Повторная отмена не отправлена."
            elif self.restart_after is not None:
                tail = "Запрос перезапуска пока не отправлен."
            else:
                tail = "Процесс жив, но этот сервис не работает. Помогает перезапуск."
            await safe_alert(
                self.alert, f"svc-stalled:{name}",
                f"⏸ <b>Фоновый сервис завис:</b> <code>{esc(name)}</code>\n"
                f"Стоит на одном ожидании {age / 60:.0f} мин: "
                f"<code>{esc(_os.path.basename(last[0]))}:{last[2]}</code> "
                f"в <code>{esc(last[1])}</code>.\n"
                f"{tail}")
            reported.append(name)
        return reported


# Порог «проход повис» по умолчанию. Был час: застрявший сервис (сверка
# каналов, прогрев, авто-ответы) час стоял мёртвым, прежде чем его снимали.
# Зависанием считается только ОДНО И ТО ЖЕ ожидание без потолка — сон,
# wait_for, очередь и замки сюда не попадают (_IDLE_AWAITS), а запрос к
# Telegram или к базе, который не ответил за 15 минут, не ответит уже никогда.
# Переопределяется INFRAGRAM_SERVICE_STALL_S без выкатки кода.
DEFAULT_STALL_S = 900.0


def stall_threshold_s() -> float:
    import os as _os
    try:
        v = float(_os.getenv("INFRAGRAM_SERVICE_STALL_S", "") or DEFAULT_STALL_S)
    except (TypeError, ValueError):
        return DEFAULT_STALL_S
    # Меньше пяти минут — уже риск снять живой медленный проход.
    return max(300.0, v)


async def run_stall_watch(
    alert: Alerter | None = None, interval: float = 60.0,
    stall_after: float | None = None, restart_after: float | None = -1.0,
) -> None:
    """Раз в `interval` с осматривать присматриваемые сервисы (см. выше).

    stall_after по умолчанию — `stall_threshold_s()` (15 мин).
    restart_after по умолчанию равен порогу тревоги: повисший дольше этого
    проход сторож снимает на перезапуск сам. None — только сообщать.
    """
    if stall_after is None:
        stall_after = stall_threshold_s()
    if restart_after is not None and restart_after < 0:
        restart_after = stall_after
    watch = StallWatch(stall_after=stall_after, alert=alert,
                       restart_after=restart_after)
    while True:
        await asyncio.sleep(interval)
        try:
            await watch.check_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("service_supervisor: осмотр зависаний не выполнен",
                        exc_info=True)


async def supervise_while_leader(
    name: str,
    fn,
    *args,
    is_leader,
    poll_s: float = 5.0,
    **supervise_kwargs,
) -> None:
    """`supervise`, но сервис живёт ТОЛЬКО пока процесс — лидер.

    Нужен горизонтальному исполнителю (OP_SHARDED_EXECUTOR=1): операции там
    разбирают все процессы-исполнители, а фоновые циклы (прогрев, призрак,
    восстановление, авто-ответы, расписания…) обязаны идти в ОДНОМ экземпляре
    — иначе каждый лишний процесс удваивал бы реальные действия аккаунтов.
    Лидер — держатель аренды исполнителя (`replica_guard.holds_executor_lease`).

    Не лидер — ждём. Стали лидером — запускаем обычный `supervise`. Потеряли
    лидерство — гасим сервис и снова ждём: новый лидер поднимет свой
    экземпляр, и двух не будет дольше одного опроса. Штатный возврат сервиса
    (выключен настройкой) завершает и эту обёртку — как у `supervise`.
    """
    def stop_warning(message, *args):
        try:
            log.warning(message, *args)
        except Exception:
            pass

    async def leader_pass():
        # The startup or restart delay can finish before the next monitor poll.
        # Check at entry to every actual pass, not just before creating the supervisor.
        if not is_leader():
            raise _LeaderAdmissionLost
        await fn(*args)

    while True:
        while not is_leader():
            await asyncio.sleep(poll_s)
        task = asyncio.create_task(
            supervise(name, leader_pass, **supervise_kwargs),
            name=f"svc:{name}")
        stop_requested = False
        try:
            while not task.done():
                await asyncio.sleep(poll_s)
                if not task.done() and not is_leader():
                    stop_warning(
                        "%s: процесс больше не лидер — фоновый сервис "
                        "останавливается до возврата лидерства", name)
                    stop_requested = True
                    task.cancel()
                    # wait не передаёт отмену обёртки уже сворачиваемому сервису.
                    await asyncio.wait({task})
                    if not task.cancelled():
                        try:
                            task.result()
                        except _LeaderAdmissionLost:
                            pass
                        except Exception as exc:
                            stop_warning("%s: сбой после потери лидерства (%s)", name, type(exc).__name__)
                    break
            else:
                # Сервис закончился сам (выключен) — как у supervise.
                if not task.cancelled():
                    try:
                        task.result()
                    except _LeaderAdmissionLost:
                        continue
                return
        except asyncio.CancelledError:
            if not stop_requested and not task.done():
                task.cancel()
            # Общий бюджет остановки остаётся у _stop_background_loops.
            # Не отмечать обёртку завершённой, пока жива уборка сервиса.
            while not task.done():
                try:
                    await asyncio.wait({task})
                except asyncio.CancelledError:
                    continue
            if not task.cancelled():
                try:
                    task.result()
                except _LeaderAdmissionLost:
                    pass
                except Exception as exc:
                    stop_warning("%s: сбой при остановке фонового сервиса (%s)", name, type(exc).__name__)
            raise
