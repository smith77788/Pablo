"""Тестовый каркас: стабы тяжёлых зависимостей + окружение.

Позволяет тестировать чистую логику (настройки, классификаторы, хелперы) без
реального Postgres/Telethon. Тяжёлые модули (telethon, Crypto опционально)
подменяются лёгкими заглушками, чтобы импорт сервисов не падал.
"""
from __future__ import annotations

import os
import sys
import types

# ── Окружение по умолчанию (не секреты) ──────────────────────────────────────
# Синтетический токен, пригодный для подписи в HTTP-тестах; к Telegram не относится.
os.environ.setdefault("MANAGER_BOT_TOKEN", "1:test-only-infragram-miniapp-signing")
os.environ.setdefault("DATABASE_URL", "postgres://test")
os.environ.setdefault("TG_API_ID", "1")
os.environ.setdefault("TG_API_HASH", "x")
os.environ.setdefault("TOKEN_ENCRYPTION_KEY", "test-encryption-secret")


def _stub(name: str) -> types.ModuleType:
    mod = types.ModuleType(name)
    mod.__path__ = []  # type: ignore[attr-defined]
    return mod


class _AnyMeta(type):
    """Метакласс: атрибут, запрошенный на самом классе _Any (не на экземпляре),
    тоже отдаёт заглушку — иначе `SomeStubbedClass.some_attr` (частый паттерн
    monkey-patch / F.field / isinstance-констант в aiogram) падает с
    AttributeError, потому что обычный __getattr__ класса не перехватывает
    доступ к атрибутам самого класса."""

    def __getattr__(cls, name):
        # Дандеры (__signature__, __wrapped__, __mro_entries__, ...) обязаны
        # реально отсутствовать — иначе inspect/functools/pickle получают
        # мусорный объект вместо AttributeError и падают своей собственной
        # TypeError глубоко внутри stdlib (см. inspect.signature()).
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        return _Any()


class _Any(metaclass=_AnyMeta):
    """Заглушка любого telethon/aiogram-класса или функции."""

    def __init__(self, *a, **k):
        pass

    def __call__(self, *a, **k):
        return self

    def __getattr__(self, name):
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        return _Any()

    def __or__(self, other):
        return _Any()

    def __ror__(self, other):
        return _Any()

    def __and__(self, other):
        return _Any()

    def __rand__(self, other):
        return _Any()

    def __invert__(self):
        return _Any()

    def __eq__(self, other):
        return _Any()

    def __ne__(self, other):
        return _Any()

    __hash__ = object.__hash__


import importlib.abc
import importlib.util


# Имена telethon-ошибок должны быть НАСТОЯЩИМИ классами-исключениями, иначе
# `except SomeTelethonError` под заглушкой падает с «catching classes that do not
# inherit from BaseException». Кэшируем по имени, чтобы `except X` и `raise X`
# ссылались на один класс.
_stub_exc_cache: dict[str, type] = {}


def _telethon_module_getattr(name: str):
    if name.endswith("Error") or name.endswith("Exception"):
        cls = _stub_exc_cache.get(name)
        if cls is None:
            cls = type(name, (Exception,), {})
            _stub_exc_cache[name] = cls
        return cls
    return _Any()


class _TelethonFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Meta-path finder (современный протокол find_spec/exec_module — работает на
    Python 3.11 И 3.12+, где легаси find_module/load_module удалён).

    Любой импорт telethon.* отдаёт лёгкую заглушку, поэтому тесты не зависят от
    полного набора подмодулей telethon (network, tl.*, …).
    """

    def find_spec(self, fullname, path=None, target=None):
        if fullname == "telethon" or fullname.startswith("telethon."):
            return importlib.util.spec_from_loader(fullname, self)
        return None

    def create_module(self, spec):
        m = _stub(spec.name)
        m.__getattr__ = _telethon_module_getattr  # type: ignore[attr-defined]
        m.TelegramClient = _Any  # type: ignore[attr-defined]
        m.StringSession = _Any  # type: ignore[attr-defined]
        return m

    def exec_module(self, module):
        return None


def _install_telethon_stubs() -> None:
    if "telethon" in sys.modules:
        return
    sys.meta_path.insert(0, _TelethonFinder())


_install_telethon_stubs()

# asyncpg C extension (protocol.protocol) не компилируется на Python 3.13.
# Стабим protocol-подмодуль чтобы import asyncpg проходил.
try:
    import asyncpg
    import asyncpg.protocol  # noqa: F401
except (ImportError, ModuleNotFoundError):
    _asyncpg = types.ModuleType("asyncpg")
    _asyncpg.__path__ = []
    _asyncpg.__version__ = "0.0.0-stub"
    _asyncpg.Pool = _Any
    _asyncpg.Record = dict
    _asyncpg.Connection = _Any
    _asyncpg.create_pool = _Any
    _asyncpg.connect = _Any
    # Классы ошибок Postgres. Без них `except asyncpg.UniqueViolationError`
    # в коде продукта падает AttributeError прямо в обработчике, и тест видит
    # не поведение продукта, а дырку в заглушке. Наследуем от Exception, чтобы
    # такой except работал и его можно было возбудить из теста.
    for _exc_name in ("PostgresError", "UniqueViolationError",
                      "ForeignKeyViolationError", "UndefinedColumnError",
                      "UndefinedTableError"):
        setattr(_asyncpg, _exc_name, type(_exc_name, (Exception,), {}))
    sys.modules.setdefault("asyncpg", _asyncpg)
    _asyncpg_proto = types.ModuleType("asyncpg.protocol")
    _asyncpg_proto.__path__ = []
    _asyncpg_proto.Protocol = _Any
    _asyncpg_proto.NO_TIMEOUT = None
    _asyncpg_proto.BUILTIN_TYPE_NAME_MAP = {}
    sys.modules["asyncpg.protocol"] = _asyncpg_proto
    _asyncpg_proto_mod = types.ModuleType("asyncpg.protocol.protocol")
    _asyncpg_proto_mod.Protocol = _Any
    _asyncpg_proto_mod.NO_TIMEOUT = None
    _asyncpg_proto_mod.BUILTIN_TYPE_NAME_MAP = {}
    sys.modules["asyncpg.protocol.protocol"] = _asyncpg_proto_mod

# aiohttp / aiogram не установлены на Python 3.13 — стабим для импорта сервисов
_STUB_MODULES = {
    "aiohttp": {"ClientSession": _Any, "ClientTimeout": _Any, "TCPConnector": _Any, "ClientError": Exception},
    "aiohttp.web": {"Response": _Any, "Request": _Any, "Application": _Any},
    "aiohttp_socks": {},
    "aiogram": {"Bot": _Any, "Dispatcher": _Any, "Router": _Any, "F": _Any(), "BaseMiddleware": _Any},
    "aiogram.client": {"default": _Any},
    "aiogram.client.default": {"DefaultBotProperties": _Any},
    "aiogram.client.session": {},
    "aiogram.client.session.aiohttp": {"AiohttpSession": _Any},
    "aiogram.enums": {"ParseMode": _Any},
    "aiogram.filters": {"Command": _Any, "CommandStart": _Any, "StateFilter": _Any},
    "aiogram.filters.callback_data": {"CallbackData": type("CallbackData", (), {
        "__init_subclass__": lambda cls, **kw: None,
        "__init__": lambda self, **kw: self.__dict__.update(kw),
        "pack": lambda self: "",
        "unpack": classmethod(lambda cls, d: cls()),
        "filter": classmethod(lambda cls, *a, **kw: lambda c: True),
    })},
    "aiogram.filters.state": {"State": _Any, "StatesGroup": _Any},
    "aiogram.fsm.context": {"FSMContext": _Any},
    "aiogram.fsm.state": {"State": _Any, "StatesGroup": _Any},
    "aiogram.fsm.storage.base": {"BaseStorage": _Any, "StorageKey": _Any, "StateType": _Any},
    "aiogram.fsm.storage.memory": {"MemoryStorage": _Any},
    "aiogram.types": {
        "Message": _Any, "CallbackQuery": _Any, "InlineKeyboardButton": _Any, "InlineKeyboardMarkup": _Any,
        "KeyboardButton": _Any, "ReplyKeyboardMarkup": _Any, "BufferedInputFile": _Any, "ErrorEvent": _Any,
        "WebAppInfo": _Any, "PhotoSize": _Any, "TelegramObject": _Any,
        "MessageOriginChannel": _Any, "MessageOriginChat": _Any, "MessageOriginHiddenUser": _Any, "MessageOriginUser": _Any,
        "BusinessConnection": _Any, "BusinessMessagesDeleted": _Any,
    },
    "aiogram.utils.keyboard": {"InlineKeyboardBuilder": _Any, "ReplyKeyboardBuilder": _Any},
}

for mod_name, attrs in _STUB_MODULES.items():
    if mod_name not in sys.modules:
        try:
            __import__(mod_name)
        except ImportError:
            m = types.ModuleType(mod_name)
            m.__path__ = []
            for k, v in attrs.items():
                setattr(m, k, v)
            sys.modules[mod_name] = m
            # Stub sub-modules
            parts = mod_name.split(".")
            for i in range(1, len(parts)):
                parent = ".".join(parts[:i])
                child = ".".join(parts[:i+1])
                if parent in sys.modules and child not in sys.modules:
                    cm = types.ModuleType(child)
                    cm.__path__ = []
                    sys.modules[child] = cm

# Termux site-packages для Python 3.13 (пакеты установлены через pip в termux)
_TERMUX_SITE = "/data/data/com.termux/files/usr/lib/python3.13/site-packages"
if os.path.isdir(_TERMUX_SITE) and _TERMUX_SITE not in sys.path:
    sys.path.insert(0, _TERMUX_SITE)

# Проект-корень в path (tests/ лежит внутри tg-manager/)
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


import pytest


import pytest_asyncio


@pytest_asyncio.fixture
async def migrated_test_dsn(monkeypatch):
    """Opt in when assertions require the production migration ledger."""
    from urllib.parse import urlsplit, urlunsplit
    from uuid import uuid4

    import asyncpg

    raw = os.getenv("INFRAGRAM_TEST_DSN")
    if not raw:
        pytest.skip("requires disposable PostgreSQL")
    endpoint = urlsplit(raw)
    if (endpoint.scheme not in {"postgres", "postgresql"}
            or endpoint.hostname not in {"127.0.0.1", "::1", "localhost"}
            or endpoint.query or endpoint.fragment or endpoint.path in {"", "/"}):
        pytest.fail("migration fixture requires an explicit local, query-free PostgreSQL DSN")

    from database import db

    # Create a database we uniquely own. Never apply migrations to, or
    # drop, the DSN's existing database; it is only the admin connection.
    name = "test_migration_" + uuid4().hex
    isolated = urlunsplit(endpoint._replace(path="/" + name))
    admin = await asyncpg.connect(raw)
    try:
        await admin.execute(f"CREATE DATABASE {name} TEMPLATE template0")
        try:
            with monkeypatch.context() as settings:
                settings.setattr(db, "DATABASE_URL", isolated)
                pool = await db.create_pool()
            try:
                async with pool.acquire() as conn:
                    assert await conn.fetchval("SELECT current_database()") == name
            finally:
                await pool.close()
            yield isolated
        finally:
            # No FORCE: unclosed connections should fail the fixture visibly.
            await admin.execute(f"DROP DATABASE {name}")
    finally:
        await admin.close()


@pytest.fixture(scope="session", autouse=True)
def _live_schema():
    """Один раз накатить схему на базу из INFRAGRAM_TEST_DSN.

    Файлы tests/*_postgres.py пропускаются целиком без этой переменной, поэтому
    в CI (где базы не было) они не выполнялись ни разу. Схему каждый из них
    накатывал сам — но не все: четыре файла молча рассчитывали на уже готовую
    базу и на свежей падали с UndefinedTableError. Делаем это здесь один раз на
    сессию, чтобы CI не зависел от того, вспомнил ли конкретный файл про схему.

    Без переменной фикстура не делает НИЧЕГО: обычный прогон без Postgres не
    трогается. Ошибки отдельных файлов схемы глушим — они идемпотентны, а
    частичный сбой не должен рушить весь прогон (так же поступают сами e2e).
    """
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        return
    import asyncio
    import glob
    import re

    async def _apply():
        import asyncpg
        conn = await asyncpg.connect(dsn)
        try:
            # Журнал наката миграций — тот же, что поднимает прод-раннер
            # (database/db.py). Без него тестовая база отличается от продовой
            # ОТСУТСТВИЕМ schema_migrations, и тесты, читающие статус наката
            # файла (status='ok'), краснеют с UndefinedTableError по причине,
            # которой в проде нет. Создаём ровно той же константой и помечаем
            # каждый чисто применённый файл применённым — как это делает раннер.
            try:
                from database.db import SCHEMA_MIGRATIONS_DDL
                await conn.execute(SCHEMA_MIGRATIONS_DDL)
            except Exception:
                SCHEMA_MIGRATIONS_DDL = None

            files = [os.path.join(_ROOT, "schema.sql")] + sorted(
                glob.glob(os.path.join(_ROOT, "schema_v*.sql")),
                key=lambda f: int(re.search(r"schema_v(\d+)", f).group(1)))
            for f in files:
                if not os.path.exists(f):
                    continue
                try:
                    with open(f, encoding="utf-8") as fh:
                        await conn.execute(fh.read())
                except Exception:
                    continue
                if SCHEMA_MIGRATIONS_DDL is not None:
                    try:
                        await conn.execute(
                            """INSERT INTO schema_migrations(filename, status, error_count, applied_at)
                               VALUES($1, 'ok', 0, now())
                               ON CONFLICT (filename) DO NOTHING""",
                            os.path.basename(f))
                    except Exception:
                        pass
            # Инлайн-миграции — часть продовой схемы: в проде их накатывает
            # mini_app на старте, а schema_v*.sql их НЕ содержат. Без них
            # тестовая база отличается от продовой, и тест краснеет (или
            # зеленеет) по причине, которой в проде нет: так
            # /api/miniapp/self_promo «ломался» на отсутствующем owner_id,
            # который в проде добавляет ровно этот список. Семь e2e-файлов
            # накатывали его каждый сам — теперь один раз на сессию здесь,
            # ровно тем же списком (единый источник истины).
            try:
                from services.mini_app_api import INLINE_MIGRATIONS
            except Exception:
                INLINE_MIGRATIONS = []
            for stmt in INLINE_MIGRATIONS:
                try:
                    await conn.execute(stmt)
                except Exception:
                    pass
        finally:
            await conn.close()

    try:
        asyncio.new_event_loop().run_until_complete(_apply())
    except Exception:
        # Нет сервера по DSN — пусть каждый e2e-файл сам честно скипнется со
        # своим сообщением, а не падает здесь на всём прогоне.
        pass


@pytest.fixture(autouse=True)
def _reset_session_mutex():
    """Сброс процессного мьютекса сессий между тестами.

    connect_client держит сессию до disconnect() возвращённого клиента (защита от
    AUTH_KEY_DUPLICATED). Юнит-тесты часто получают мок-клиент и НЕ отключают его —
    в реальном коде это делает finally вызывающего. Без сброса «зависший» захват из
    одного теста заставил бы следующий ждать/падать SessionBusyError. Чистим до и
    после каждого теста; account_manager импортируем лениво (может быть не нужен).
    """
    try:
        from services import account_manager as _am
        with _am._session_inuse_lock:
            _am._session_inuse.clear()
    except Exception:
        pass
    yield
    try:
        from services import account_manager as _am
        with _am._session_inuse_lock:
            _am._session_inuse.clear()
    except Exception:
        pass


def _clear_executor_lease_state() -> None:
    try:
        from services import replica_guard as _rg
        _rg._local_lease_windows.clear()
        _rg._lease_held_by = None
        _rg._lease_confirmed_at = 0.0
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _reset_executor_lease_state():
    """Процессная память об аренде исполнителя не переходит из теста в тест.

    `op_worker.shutdown` отпускает аренду с `retire=True`: в проде это значит
    «этот процесс больше очередь не берёт до конца жизни», и окно аренды
    своего `_WORKER_ID` остаётся закрытым. В прогоне тестов процесс один, и
    тест, который после такого соседа поднимает настоящий `op_worker.run`,
    навсегда получал отказ в аренде («аренда у неизвестно») и падал по
    таймауту. Падение зависело только от того, какие файлы попали в одну часть
    CI, поэтому всплывало после любого добавленного файла тестов
    (test_owner_quick_health_start_notice_postgres, прод b116dff).

    Само поведение аренды стерегут test_one_executor_at_a_time_postgres и
    test_executor_retire_handoff_postgres.
    """
    _clear_executor_lease_state()
    yield
    _clear_executor_lease_state()


def _clear_op_worker_claims() -> None:
    try:
        from services import op_worker as _ow
        _ow._accounts_in_use.clear()
        _ow._operation_account_locks.clear()
        _ow._claim_ledger.clear()
        # Кэш `_is_cancelled` (op_id → «отменена?», TTL 5с) — процессный.
        # Тест, зовущий исполнителя с op_id=1, после соседа, который кэшировал
        # для этой же единицы «отменена», получал `status=cancelled` вместо
        # работы: CI краснел раз в несколько прогонов (`contacts_device_sync`).
        _ow._cancel_cache.clear()
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _no_background_hold_wait():
    """Захват под операцию ждёт аккаунты, занятые фоновым циклом, до
    `_BG_HOLD_WAIT_S` (45 с в проде). Тесты, кладущие аккаунт в
    `_accounts_in_use` руками, моделируют «занят» и ждали бы зря. Само ожидание
    проверяет `tests/test_fleet_fair_share.py`, ставя своё значение."""
    try:
        from services import op_worker as _ow
    except Exception:
        yield
        return
    saved = _ow._BG_HOLD_WAIT_S
    _ow._BG_HOLD_WAIT_S = 0.0
    yield
    _ow._BG_HOLD_WAIT_S = saved


@pytest.fixture(autouse=True)
def _reset_account_claims():
    """Сброс реестра захваченных аккаунтов между тестами.

    Ровно та же природа, что у мьютекса сессий выше. Захват аккаунта под живую
    сессию (`try_claim_account` / `_claim_available_accounts`) освобождается
    централизованно — в `finally` у `_run_op_task`. Юнит-тесты зовут исполнителя
    НАПРЯМУЮ, минуя этот раннер, поэтому захват остаётся висеть и следующий тест
    получает «⏳ аккаунт занят другой операцией» вместо работы.

    В проде такого пути нет: исполнителей вызывает только таблица диспетча
    внутри `_run_op_task`, где освобождение безусловное. Это изоляция тестов
    друг от друга, а не обход защиты — саму защиту стережёт
    `tests/test_executors_claim_sessions.py`.
    """
    _clear_op_worker_claims()
    yield
    _clear_op_worker_claims()


@pytest.fixture(autouse=True)
def _no_leaked_operation_context():
    """«Чья это операция» (`op_worker._current_op`, `shared_sessions._current_owner`)
    — ContextVar. В проде её ставит только `_run_op_task` внутри своей задачи.
    Если код теста поставил её вне задачи, значение остаётся в главном контексте
    и наследуется всеми следующими тестами: фоновый захват аккаунта тогда идёт
    как захват операции, и к нему присоединяется другая операция. Ровно так в CI
    падал test_ghost_claim_blocks_operation_claim_same_account (`7 in [7, 8]`);
    воспроизведено подсадкой `_current_op.set(5)` перед ним. Каждый тест
    начинает «вне операции», а всё, что он поставил, откатывается."""
    import sys as _sys
    tokens = []
    for name, attr in (("services.op_worker", "_current_op"),
                       ("services.shared_sessions", "_current_owner")):
        var = getattr(_sys.modules.get(name), attr, None)
        if var is not None:
            tokens.append((var, var.set(None)))
    yield
    for var, token in reversed(tokens):
        var.reset(token)


@pytest.fixture(autouse=True)
def _clear_invite_entity_cache():
    """Кэш разрешённой сущности группы (mass_inviter_engine._ENTITY_CACHE) —
    process-local и живёт между вызовами invite_batch НАМЕРЕННО (чтобы уже
    вступивший аккаунт не дёргал CheckChatInviteRequest на каждый батч). В тестах
    это межтестовое загрязнение: один и тот же (acc_id, group) во втором тесте
    вернул бы сущность из первого. Чистим до и после каждого теста."""
    import sys as _sys

    def _clear():
        m = _sys.modules.get("services.mass_inviter_engine")
        if m is not None:
            try:
                m._ENTITY_CACHE.clear()
            except Exception:
                pass
    _clear()
    yield
    _clear()


@pytest.fixture(autouse=True)
def _reset_llm_gate():
    """Паузы моделей ИИ (services/llm_gate) — процессное состояние: тест, где
    модель «упёрлась в лимит», иначе оставил бы её на паузе для всех следующих."""
    try:
        from services import llm_gate as _lg
    except Exception:
        yield
        return
    _lg._STATE.update(pool=None, cool={}, loaded_at=0.0)
    yield
    _lg._STATE.update(pool=None, cool={}, loaded_at=0.0)


@pytest.fixture(autouse=True)
def _reset_flood_engine_state():
    """Локальная память flood_engine (паузы после FloodWait/PeerFlood, полы
    частоты запросов) — процессное состояние, ключ — id аккаунта. В свежей
    базе каждого теста id снова начинаются с 1, поэтому пауза, которую тест
    честно поставил «своему» аккаунту 1, доставалась соседу: дверь выбора
    (select_all_active) молча убирала аккаунт 1 у тестов, которые шли после
    сквозного сценария с PeerFlood. По отдельности всё зелёное, в общем
    прогоне части 1 — четыре красных. Чистим до и после каждого теста."""
    import sys as _sys

    def _clear():
        m = _sys.modules.get("services.flood_engine")
        if m is None:
            return
        for name in ("_flood_state", "_hydrated", "_hydrated_at", "_dirty",
                     "_request_floor", "_floor_unsaved"):
            obj = getattr(m, name, None)
            if hasattr(obj, "clear"):
                obj.clear()
    _clear()
    yield
    _clear()


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    """Лимитер частоты запросов (services/security) — процессное состояние,
    общее на весь прогон. Ключ незалогиненного запроса — адрес клиента, а у
    всех тестов, которые поднимают настоящий сервер мини-аппа, он один и тот
    же: 127.0.0.1. Окно — минута, потолок — 120 запросов, и в полном прогоне
    эти запросы складываются: тест, которому не повезло оказаться после
    соседей, получал 429 вместо своего ответа.

    Так трое суток держался красный CI: по отдельности и даже всей группой
    tests/test_miniapp_*.py три теста (пустая загрузка в облако и два про
    срок жизни токена живого потока) проходили, а в полном прогоне падали —
    загрязнение видно только на объёме.

    Лимитер при этом работает правильно и остаётся включённым: чистим ему
    счётчики до и после каждого теста, чтобы тест мерил свой продукт, а не
    остатки чужого трафика."""
    import sys as _sys

    def _clear():
        m = _sys.modules.get("services.security")
        if m is None:
            return
        try:
            m._rate_limiter._requests.clear()
            m._rate_limiter._last_sweep = 0.0
        except Exception:
            pass
    _clear()
    yield
    _clear()


_SECURITY_KNOBS = ("_RATE_LIMIT_ENABLED", "_RATE_LIMIT_WINDOW", "_RATE_LIMIT_MAX_REQUESTS",
                   "_RATE_LIMIT_AUTH_MAX", "_RATE_LIMIT_USER_MAX", "_RATE_LIMIT_MAX_KEYS",
                   "_TRUSTED_PROXY_HOPS")


@pytest.fixture(autouse=True)
def _restore_security_limits():
    """Пороги лимитера читаются из окружения ПРИ ИМПОРТЕ services.security, и
    тесты лимитера перечитывают модуль (`importlib.reload`) с узкими порогами —
    например RATE_LIMIT_MAX_REQUESTS=5. monkeypatch возвращает окружение, но
    модуль остаётся перечитанным: его миддлварь (общая для всех серверов
    мини-аппа в процессе) дальше пускала пять запросов в минуту с 127.0.0.1.

    Так в CI неделями краснел test_persona_knows_people (429 вместо 200): в
    одиночку зелёный, в части набора — после test_auth_endpoints_rate_limit.

    Фикстура стоит раньше monkeypatch теста, значит и разбирается ПОСЛЕ него —
    окружение к этому моменту уже прежнее, и перечитанный модуль получает
    штатные пороги."""
    import importlib as _il
    import sys as _sys

    def _knobs():
        m = _sys.modules.get("services.security")
        return None if m is None else tuple(getattr(m, k, None) for k in _SECURITY_KNOBS)
    before = _knobs()
    yield
    m = _sys.modules.get("services.security")
    if m is not None and before is not None and _knobs() != before:
        _il.reload(m)


@pytest.fixture(autouse=True)
def _reset_worker_pools():
    """Пул БД воркера операций и предохранителя — процессное состояние.

    `op_worker.init_op_worker_pool(pool)` прокидывает пул и в
    `op_circuit_breaker.set_pool(pool)`. Тесты зовут его с пулом-заглушкой, у
    которой `fetchrow` отвечает одной и той же заготовленной строкой на ЛЮБОЙ
    запрос. Свой `_db_pool` такие тесты за собой убирают, а пул предохранителя
    остаётся висеть на весь прогон — и следующий тест, работающий с НАСТОЯЩЕЙ
    базой, получает от предохранителя чужую строку вместо своей:

        row = {'retry_count': 0, 'max_retries': 3}
        KeyError: 'failures'   (op_circuit_breaker._cb_from_row)

    Так падал `tests/test_contacts_sync_e2e_postgres.py` — зелёный по
    отдельности, красный в полном прогоне, то есть ровно то загрязнение, которое
    видно только на объёме. Предохранитель при этом исправен: чистим ему пул до
    и после каждого теста, кто его задал — задаст снова.
    """
    import sys as _sys

    def _clear():
        for name, attr in (("services.op_worker", "_db_pool"),
                           ("services.op_circuit_breaker", "_db_pool")):
            m = _sys.modules.get(name)
            if m is not None:
                try:
                    setattr(m, attr, None)
                except Exception:
                    pass
    _clear()
    yield
    _clear()


# ── Деление набора на части для CI (tests/sharding.py) ──────────────────────
_SHARD_FILES: "set[str] | None" = None


def pytest_configure(config):
    global _SHARD_FILES
    from tests import sharding as _sh

    spec = _sh.parse_shard(os.getenv(_sh.ENV))
    if spec is not None:
        _SHARD_FILES = _sh.files_for(*spec)


def _files_word(n: int) -> str:
    """«1 файл», «373 файла», «375 файлов» — владелец читает по-русски."""
    if n % 10 == 1 and n % 100 != 11:
        return "файл"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return "файла"
    return "файлов"


def shard_line() -> str | None:
    """«часть 2/4: 372 файла, отпечаток раскладки abc123…» — или None, если
    набор идёт целиком.

    Без этой строки красная часть не воспроизводима: номер части зависит от
    всего списка файлов (см. sharding.layout_id), и у соседнего дерева под тем
    же номером лежат ДРУГИЕ файлы."""
    from tests import sharding as _sh

    spec = _sh.parse_shard(os.getenv(_sh.ENV))
    if spec is None:
        return None
    k, n = spec
    cnt = len(_SHARD_FILES or ())
    return (f"часть набора {k}/{n}: {cnt} {_files_word(cnt)}, "
            f"отпечаток раскладки {_sh.layout_id()}")


def pytest_report_header(config):
    return shard_line()


def pytest_sessionstart(session):
    """Печатаем строку САМИ, а не только шапкой.

    В pytest.ini стоит addopts = -q, и CI зовёт pytest тоже с -q: в тихом
    режиме вывод pytest_report_header не показывается вовсе. Мерка, которой не
    видно в настоящем прогоне, не мерка — поэтому пишем прямо в отчётчик, и
    пишем В НАЧАЛЕ: часть, убитую по таймауту, видно только по началу вывода.
    """
    line = shard_line()
    if not line:
        return
    tr = session.config.pluginmanager.get_plugin("terminalreporter")
    if tr is not None:
        tr.write_line(line)


def pytest_ignore_collect(collection_path, config):
    """Файл чужой части не импортируется вовсе — делится и сбор, не только
    прогон. Касается только файлов тестов верхнего уровня tests/."""
    if _SHARD_FILES is None:
        return None
    name = collection_path.name
    if (name.startswith("test_") and name.endswith(".py")
            and collection_path.parent.name == "tests"):
        return name not in _SHARD_FILES or None
    return None
