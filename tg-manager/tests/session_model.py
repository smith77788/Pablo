"""Перебор порядков событий на общем подключении аккаунта (проверка моделей).

ЗАЧЕМ. Самый дорогой сбой флота — второе живое подключение к той же сессии:
Telegram видит ключ с двух мест и отвечает AUTH_KEY_DUPLICATED, а ключ после
этого бывает отозван навсегда. Обычный тест проверяет один порядок событий,
который придумал автор. Ошибка же прячется в порядке, о котором не подумали:
«подключение зависло, пока соседняя операция отключалась, а проверка
аккаунта пришла между ними».

КАК. Здесь работает НАСТОЯЩИЙ код: `services/shared_sessions.py` (общее
подключение), мьютекс сессии и `connect_client` из `services/account_manager.py`,
проверка аккаунта `check_account_status_full`. Подменён только Telegram:
`FakeClient` повторяет то поведение Telethon, от которого зависит мьютекс, —
`is_connected()` становится False В НАЧАЛЕ отключения, а сокет закрывается
позже, после нескольких ожиданий (так устроен `MTProtoSender._disconnect`).

Каждое место, где настоящий код ждёт внешний мир, — «ворота»: подключение
сокета, его закрытие, ответ на запрос, следующая команда операции. Цикл
событий работает на виртуальных часах и крутится только до тишины, когда все
задачи стоят у ворот или на таймерах. Дальше перебор решает, что случится:
какие ворота открыть и с каким исходом, начать ли новую операцию или
проверку, отменить ли операцию, оборвать ли сеть, сдвинуть ли часы.

Перебор идёт в ширину (короткие последовательности раньше длинных), поэтому
первое найденное нарушение — самое короткое. Каждый путь проигрывается с нуля
(stateless model checking, как у CHESS и проверщика в языке Blood), а
одинаковые состояния склеиваются по отпечатку, чтобы не перебирать их дважды.

ЧТО ПРОВЕРЯЕТСЯ:
  * никогда два открытых сокета на одну сессию одновременно;
  * в конце любого пути, если дать всему завершиться (ворота открыть, операции
    отпустить, время сдвинуть): ни одна задача не висит, сокетов нет, мьютекс
    сессии свободен, у общего подключения нет живого клиента.

Запуск отдельно, глубже, чем в тестах:
    python -m tests.session_model --depth 12
"""
from __future__ import annotations

import asyncio
import collections
import itertools
import logging
import random
import time as _time
from dataclasses import dataclass, field
from typing import Any

SESSION = "model-check-session-" + "x" * 24
_RUN_NO = itertools.count(1)
ACC = {"id": 7, "owner_id": 1}
CALL_TIMEOUT_S = 15.0   # таймаут вызывающего на запрос (как у операций)
AGE_STEP_S = 301.0      # на столько «стареют» записи мьютекса (порог — 300 с)


class AuthKeyDuplicatedError(Exception):
    """Имя важно: общее подключение узнаёт отравление по имени класса."""


class GetUsersRequest:
    """Запрос get_me: по имени класса общее подключение решает, чтение это или запись."""


class _Me:
    id = 1
    first_name = "Модель"
    last_name = ""
    username = None
    phone = None
    premium = False
    photo = None


class _VLoop(asyncio.SelectorEventLoop):
    """Цикл событий на виртуальных часах: время двигает только перебор."""

    def __init__(self) -> None:
        super().__init__()
        self.vt = 1000.0

    def time(self) -> float:
        return self.vt


class _Clock:
    """Подмена модуля `time` в проверяемых модулях: те же виртуальные часы."""

    def __init__(self, loop: _VLoop) -> None:
        self._loop = loop

    def monotonic(self) -> float:
        return self._loop.vt

    def time(self) -> float:
        return 1.7e9 + self._loop.vt

    def __getattr__(self, name: str) -> Any:
        return getattr(_time, name)


@dataclass
class Gate:
    kind: str            # connect | close | req | cmd
    who: str             # кто ждёт (имя задачи)
    client: FakeClient | None
    fut: asyncio.Future
    outcomes: tuple

    def label(self) -> str:
        c = f" c{self.client.n}" if self.client is not None else ""
        return f"{self.who}:{self.kind}{c}"


class _Sender:
    def __init__(self, client: FakeClient) -> None:
        self._client = client

    async def _disconnect(self, error=None):
        await self._client._teardown(error)


class FakeClient:
    """Telegram-клиент с поведением Telethon там, где на нём держится мьютекс."""

    def __init__(self, world: World) -> None:
        self.w = world
        self.n = next(world.client_no)
        self._user_connected = False
        self.sock = False
        self._sender = _Sender(self)
        world.clients.append(self)

    # Telethon: is_connected() — это «пользователь не звал disconnect».
    def is_connected(self) -> bool:
        return self._user_connected

    async def connect(self):
        self.w.open_socket(self)
        try:
            out = await self.w.gate("connect", self, ("ok", "fail"))
        except BaseException:
            self.w.close_socket(self)
            raise
        if out == "fail":
            self.w.close_socket(self)
            raise ConnectionError("fake: подключение не удалось")
        self._user_connected = True

    async def disconnect(self):
        await self._teardown(None)

    async def _teardown(self, error):
        # Как MTProtoSender._disconnect: флаг снимается сразу, сокет
        # закрывается после ожиданий, висящие запросы получают ошибку (или
        # отмену, если ошибки нет).
        self._user_connected = False
        for g in list(self.w.gates):
            if g.client is self and g.kind == "req" and not g.fut.done():
                if error is not None:
                    g.fut.set_exception(error)
                else:
                    g.fut.cancel()
        if not self.sock:
            return
        try:
            await self.w.gate("close", self, ("ok",))
        finally:
            self.w.close_socket(self)

    async def _call(self, sender, request, *a, **k):
        if not self._user_connected:
            raise ConnectionError("fake: нет подключения")
        out = await self.w.gate("req", self, ("ok", "dup"))
        if out == "dup":
            raise AuthKeyDuplicatedError("fake: AUTH_KEY_DUPLICATED")
        return _Me()

    def __call__(self, request):
        return self._call(self._sender, request)

    async def get_me(self):
        return await self._call(self._sender, GetUsersRequest())

    def add_event_handler(self, *a, **k):
        return None   # обработчики событий модели не нужны

    def remove_event_handler(self, *a, **k):
        return None

    def drop(self) -> None:
        """Сеть оборвалась, автопереподключение Telethon не удалось."""
        self._user_connected = False
        for g in list(self.w.gates):
            if g.client is self and g.kind == "req" and not g.fut.done():
                g.fut.set_exception(ConnectionError("fake: сеть оборвалась"))
        self.w.close_socket(self)


@dataclass
class Config:
    ops: int = 2            # операции на одном аккаунте
    checks: tuple = ("ro",)  # проверки аккаунта: ro (только чтение) | rw
    drops: int = 1          # обрывов сети на путь
    ages: int = 1           # больших сдвигов часов на путь
    cancels: int = 1        # отмен операций на путь


class World:
    """Один прогон: свежий цикл, свежее состояние модулей, путь выборов."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.loop = _VLoop()
        self.loop.set_exception_handler(lambda loop, ctx: None)
        self.client_no = itertools.count(1)
        self.clients: list[FakeClient] = []
        self.gates: list[Gate] = []
        self.violations: list[str] = []
        self.log: list[str] = []
        self.tasks: dict[str, asyncio.Task] = {}
        self.used = collections.Counter()
        # Своя сессия на прогон: задача прошлого прогона, добитая сборщиком
        # мусора, не может тронуть мьютекс этого (ключ мьютекса — по сессии).
        self.session = f"{SESSION}-{next(_RUN_NO)}"

    # ── мир Telegram ────────────────────────────────────────────────────────
    def open_socket(self, c: FakeClient) -> None:
        others = [o for o in self.clients if o is not c and o.sock]
        if others:
            self.violations.append(
                f"второе подключение к сессии: c{c.n} открывает сокет, пока открыт "
                + ", ".join(f"c{o.n}" for o in others))
        c.sock = True

    def close_socket(self, c: FakeClient) -> None:
        c.sock = False

    def gate(self, kind: str, client, outcomes: tuple) -> asyncio.Future:
        t = asyncio.current_task()
        who = t.get_name() if t is not None and t.get_name() in self.tasks else "фон"
        g = Gate(kind, who, client, self.loop.create_future(), outcomes)
        self.gates.append(g)
        return g.fut

    # ── цикл событий ────────────────────────────────────────────────────────
    def _next_timer(self) -> float | None:
        whens = [h.when() for h in self.loop._scheduled if not h.cancelled()]
        return min(whens) if whens else None

    def settle(self) -> None:
        loop = self.loop
        for _ in range(200_000):
            nt = self._next_timer()
            if loop._ready or (nt is not None and nt <= loop.vt):
                loop._run_once()
            else:
                break
        else:  # pragma: no cover - защита от вечного цикла без времени
            self.violations.append("цикл событий не затихает без хода времени")
        self.gates = [g for g in self.gates if not g.fut.done()]

    def advance_to(self, target: float) -> None:
        while True:
            nt = self._next_timer()
            if nt is None or nt > target:
                break
            self.loop.vt = max(self.loop.vt, nt)
            self.settle()
        self.loop.vt = max(self.loop.vt, target)
        self.settle()

    # ── участники ───────────────────────────────────────────────────────────
    async def _op(self, name: str) -> None:
        from services import account_manager as am
        h = am._make_client(self.session, ACC)
        try:
            await h.connect()
            while True:
                cmd = await self.gate("cmd", None, ("use", "release", "reconnect"))
                if cmd == "release":
                    return
                if cmd == "reconnect":
                    await h.connect()
                    continue
                try:
                    await asyncio.wait_for(h.get_me(), timeout=CALL_TIMEOUT_S)
                except (TimeoutError, ConnectionError, OSError, AuthKeyDuplicatedError):
                    pass
        finally:
            await am.safe_disconnect(h)

    async def _check(self, name: str, mode: str) -> None:
        from services import account_manager as am

        async def _on_alive(client, profile):
            return None
        await am.check_account_status_full(
            self.session, dict(ACC), check_spambot=False,
            on_alive=None if mode == "ro" else _on_alive)

    def _start(self, name: str) -> None:
        if name.startswith("O"):
            coro = self._op(name)
        else:
            coro = self._check(name, name.split("-", 1)[1])
        self.tasks[name] = self.loop.create_task(coro, name=name)

    # ── выборы ──────────────────────────────────────────────────────────────
    def actor_names(self) -> list[str]:
        return [f"O{i}" for i in range(self.cfg.ops)] + [f"H-{m}" for m in self.cfg.checks]

    def choices(self) -> list[str]:
        out: list[str] = []
        for name in self.actor_names():
            if name not in self.tasks:
                out.append(f"start {name}")
        for i, g in enumerate(self.gates):
            for o in g.outcomes:
                out.append(f"{g.label()} -> {o} #{i}")
        if self.used["cancel"] < self.cfg.cancels:
            for name, t in self.tasks.items():
                if name.startswith("O") and not t.done():
                    out.append(f"cancel {name}")
        if self.used["drop"] < self.cfg.drops:
            for c in self.clients:
                if c._user_connected and c.sock:
                    out.append(f"drop c{c.n}")
        if self._next_timer() is not None:
            out.append("tick")
        if self.used["age"] < self.cfg.ages:
            out.append("age")
        return out

    def apply(self, choice: str) -> None:
        self.log.append(choice)
        if choice.startswith("start "):
            self._start(choice[6:])
        elif choice.startswith("cancel "):
            self.used["cancel"] += 1
            self.tasks[choice[7:]].cancel()
        elif choice.startswith("drop c"):
            self.used["drop"] += 1
            n = int(choice[6:])
            next(c for c in self.clients if c.n == n).drop()
        elif choice == "tick":
            nt = self._next_timer()
            if nt is not None:
                self.advance_to(nt)
        elif choice == "age":
            # «Это подключение открыли давно»: записи мьютекса становятся
            # старше _SESSION_INUSE_STALE_S, а часы не двигаются, иначе
            # заодно сработали бы все таймауты и окно, где что-то
            # закрывается, никогда не совпало бы со старой записью.
            from services import account_manager as am
            self.used["age"] += 1
            with am._session_inuse_lock:
                for k, rec in list(am._session_inuse.items()):
                    if isinstance(rec, tuple):
                        am._session_inuse[k] = (rec[0] - AGE_STEP_S,) + tuple(rec[1:])
        else:
            idx = int(choice.rsplit("#", 1)[1])
            out = choice.split(" -> ", 1)[1].split(" #", 1)[0]
            g = self.gates[idx]
            if not g.fut.done():
                g.fut.set_result(out)
        self.settle()

    # ── отпечаток состояния ─────────────────────────────────────────────────
    def fingerprint(self) -> Any:
        from services import account_manager as am
        from services import shared_sessions as ss
        canon: dict[int, int] = {}

        def cid(c) -> int | None:
            if c is None:
                return None
            return canon.setdefault(id(c), len(canon))

        entries = []
        for e in ss._entries.values():
            entries.append((e.refs, cid(e.client), e.poisoned, e.idle_handle is not None))
        mutex = []
        now = 1.7e9 + self.loop.vt
        for rec in am._session_inuse.values():
            if isinstance(rec, tuple):
                ref = rec[1]
                holder = ref() if ref is not None else None
                mutex.append(("rec", cid(holder) if holder is not None else ("blind" if ref is None else "dead"),
                              (now - rec[0]) >= am._SESSION_INUSE_STALE_S))
            else:
                mutex.append(("health", cid(rec.client)))
        gates = [(g.kind, g.who, cid(g.client)) for g in self.gates]
        clients = sorted((cid(c), c._user_connected, c.sock,
                          getattr(c, "_infragram_closing", False) is True)
                         for c in self.clients
                         if c.sock or c._user_connected or id(c) in canon)
        timers = sorted(round(h.when() - self.loop.vt, 2)
                        for h in self.loop._scheduled if not h.cancelled())
        tasks = sorted((n, t.done()) for n, t in self.tasks.items())
        return (tuple(entries), tuple(mutex), tuple(gates), tuple(clients),
                tuple(timers), tuple(tasks), tuple(sorted(self.used.items())))

    # ── завершение ──────────────────────────────────────────────────────────
    def drain(self) -> list[str]:
        """Дать всему завершиться и проверить, что ничего не повисло и не утекло."""
        from services import account_manager as am
        from services import shared_sessions as ss
        prefer = {"cmd": "release", "connect": "ok", "req": "ok", "close": "ok"}
        start_vt = self.loop.vt
        for _ in range(2000):
            if self.gates:
                g = self.gates[0]
                g.fut.set_result(prefer[g.kind])
                self.settle()
                continue
            nt = self._next_timer()
            if nt is None or nt - start_vt > 4000:
                break
            self.advance_to(nt)
        problems = []
        hung = [n for n, t in self.tasks.items() if not t.done()]
        if hung:
            problems.append("задача висит вечно: " + ", ".join(hung))
        open_ = [f"c{c.n}" for c in self.clients if c.sock]
        if open_:
            problems.append("сокет остался открытым: " + ", ".join(open_))
        if am._session_inuse:
            problems.append("мьютекс сессии не освобождён")
        live = [e for e in ss._entries.values() if e.client is not None]
        if live:
            problems.append(f"общее подключение не закрыто (держателей {live[0].refs})")
        return problems

    def close(self) -> None:
        """Довести до конца ВСЕ задачи цикла: недобитая корутина, собранная
        потом сборщиком мусора, выполнила бы свой finally посреди чужого
        прогона."""
        for _ in range(50):
            pending = [t for t in asyncio.all_tasks(self.loop) if not t.done()]
            if not pending:
                break
            for t in pending:
                t.cancel()
            for _ in range(200):
                self.settle()
                if not self.gates:
                    break
                for g in list(self.gates):
                    if not g.fut.done():
                        g.fut.set_result(g.outcomes[0] if g.kind != "cmd" else "release")
            nt = self._next_timer()
            if nt is not None:
                self.advance_to(nt)
        self.loop.close()


class _Patched:
    """Подмены на время одного прогона (и только их)."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.saved: list[tuple[Any, str, Any]] = []

    def _set(self, obj, name, value) -> None:
        self.saved.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def __enter__(self):
        from services import account_manager as am
        from services import shared_sessions as ss
        w = self.world

        def fake_make_client(session_string="", device=None, low_risk=False,
                             _no_pool=False, _force_direct=False,
                             _mutex_managed=False, _no_share=False):
            # Та же развилка, что у настоящего _make_client: держатель общего
            # подключения, иначе клиент; «сырой» клиент — под мьютексом.
            if not _mutex_managed and not _no_share and not _force_direct:
                h = am._shared_handle(session_string, device, low_risk=low_risk,
                                      action_type="op", retry_auth_dup=False,
                                      _no_pool=_no_pool)
                if h is not None:
                    return h
            c = FakeClient(w)
            if not _mutex_managed:
                key = am._session_key(session_string, device)
                if key:
                    am._wrap_client_session_mutex(c, key)
            return c

        async def _noop_async(*a, **k):
            return True

        clock = _Clock(w.loop)
        self._set(am, "_make_client", fake_make_client)
        self._set(am, "_record_proxy_ok", lambda *a, **k: None)
        self._set(am, "_record_proxy_fail", lambda *a, **k: None)
        self._set(am, "mark_online", _noop_async)
        self._set(am, "time", clock)
        self._set(ss, "time", clock)
        self._set(ss, "read_gap_s", lambda: 0.0)
        self._set(ss, "write_gap_s", lambda: 0.0)
        ss.force(True)
        ss._entries.clear()
        ss._soft.clear()
        with am._session_inuse_lock:
            am._session_inuse.clear()
        random.seed(0)
        asyncio.events._set_running_loop(w.loop)
        return self

    def __exit__(self, *exc):
        from services import account_manager as am
        from services import shared_sessions as ss
        try:
            self.world.close()
        finally:
            asyncio.events._set_running_loop(None)
            for obj, name, value in reversed(self.saved):
                setattr(obj, name, value)
            ss.force(None)
            ss._entries.clear()
            ss._soft.clear()
            with am._session_inuse_lock:
                am._session_inuse.clear()
        return False


@dataclass
class Outcome:
    violations: list          # нарушения по ходу пути
    choices: list             # что может случиться дальше
    fingerprint: Any          # отпечаток состояния в конце пути
    leftovers: list           # что повисло или утекло, если дать всему завершиться


def run(cfg: Config, path: tuple, *, drain: bool = True) -> Outcome:
    """Проиграть путь выборов с нуля; в конце (drain) дать всему завершиться."""
    w = World(cfg)
    prev = logging.root.manager.disable
    logging.disable(logging.CRITICAL)   # тысячи прогонов: логи только мешают
    try:
        with _Patched(w):
            w.settle()
            for ch in path:
                if ch not in w.choices():
                    raise RuntimeError(f"путь не воспроизводится: {ch!r} среди {w.choices()}")
                w.apply(ch)
                if w.violations:
                    return Outcome(list(w.violations), [], None, [])
            choices, fp = w.choices(), w.fingerprint()
            leftovers = w.drain() if drain else []
            return Outcome([], choices, fp, list(w.violations) + leftovers)
    finally:
        logging.disable(prev)


@dataclass
class Report:
    states: int
    paths: int
    counterexample: tuple | None = None
    violations: list = field(default_factory=list)


def explore(cfg: Config, max_depth: int, *, max_states: int = 200_000,
            liveness: bool = True) -> Report:
    """Перебор в ширину: первое найденное нарушение — самое короткое."""
    seen: set = set()
    queue: collections.deque = collections.deque([()])
    paths = 0
    while queue:
        path = queue.popleft()
        paths += 1
        res = run(cfg, path, drain=liveness)
        if res.violations:
            return Report(len(seen), paths, path, res.violations)
        if res.fingerprint in seen:
            continue
        seen.add(res.fingerprint)
        if res.leftovers:
            return Report(len(seen), paths, path + ("…дать всему завершиться",),
                          res.leftovers)
        if len(seen) >= max_states:
            break
        if len(path) < max_depth:
            for ch in res.choices:
                queue.append(path + (ch,))
    return Report(len(seen), paths)


def format_report(rep: Report) -> str:
    if rep.counterexample is None:
        return f"нарушений нет: состояний {rep.states}, путей {rep.paths}"
    steps = "\n".join(f"  {i + 1}. {s}" for i, s in enumerate(rep.counterexample))
    return ("НАРУШЕНИЕ (кратчайший путь):\n" + steps + "\n" + "\n".join(
        "  ⇒ " + v for v in rep.violations))


if __name__ == "__main__":  # pragma: no cover - ручной глубокий прогон
    import argparse
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import tests.conftest as _ct
    _ct._install_telethon_stubs()
    ap = argparse.ArgumentParser()
    ap.add_argument("--depth", type=int, default=10)
    ap.add_argument("--ops", type=int, default=2)
    ap.add_argument("--checks", default="ro")
    ap.add_argument("--max-states", type=int, default=500_000)
    a = ap.parse_args()
    cfg = Config(ops=a.ops, checks=tuple(x for x in a.checks.split(",") if x))
    t0 = _time.time()
    rep = explore(cfg, a.depth, max_states=a.max_states)
    print(format_report(rep), f"({_time.time() - t0:.1f}с)")
