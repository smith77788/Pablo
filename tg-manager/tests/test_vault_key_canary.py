"""Смена ключа шифрования замечается на старте, а не по одному аккаунту.

Все секреты продукта — строки сессий (tg_accounts, booster_sessions), прокси
(user_proxies), токены ботов (bot_warehouse), ключи SMM-панелей (smm_panels) —
лежат зашифрованными одним ключом из token_vault. Если ключ сменился,
расшифровка падает не сразу, а при первом обращении к каждой строке: аккаунты
по одному перестают подключаться, прокси «не работают», и в логе остаётся лишь
троттленное предупреждение token_vault раз в минуту. Со стороны это выглядит
как отказ Telegram, а не как ошибка конфигурации.

Сменить ключ незаметно легче всего, когда TOKEN_ENCRYPTION_KEY не задан: тогда
ключ выводится из токена бота, и обычная ротация токена бота обесценивает всё
хранилище.

Канарейка — строка, зашифрованная тем же ключом и сохранённая рядом с
секретами. Каждый старт её расшифровывает и, если не выходит, говорит об этом
прямо, со списком того, что стало нечитаемым.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from database import db
from database.repos import vault_key_check
from services import token_vault


def _run(coro):
    return asyncio.run(coro)


class _Conn:
    """Соединение-заглушка с одной строкой vault_key_check."""

    def __init__(self, canary: str | None = None, table_missing: bool = False):
        self.canary = canary
        self.table_missing = table_missing
        self.executed: list[str] = []

    async def execute(self, q, *a):
        self.executed.append(" ".join(q.split()))
        if "INSERT INTO vault_key_check" in q:
            self.canary = a[0]
        return None

    async def fetchrow(self, q, *a):
        if self.table_missing:
            raise RuntimeError('relation "vault_key_check" does not exist')
        if self.canary is None:
            return None
        return {"canary": self.canary}


def _with_key(key: str):
    """Подменить ключ шифрования на время одного вызова."""
    return _KeyCtx(key)


class _KeyCtx:
    def __init__(self, key):
        self.key = key

    def __enter__(self):
        self.prev = os.environ.get("TOKEN_ENCRYPTION_KEY")
        os.environ["TOKEN_ENCRYPTION_KEY"] = self.key
        return self

    def __exit__(self, *a):
        if self.prev is None:
            os.environ.pop("TOKEN_ENCRYPTION_KEY", None)
        else:
            os.environ["TOKEN_ENCRYPTION_KEY"] = self.prev
        return False


def test_first_start_saves_canary():
    conn = _Conn(canary=None)
    with _with_key("ключ-один"):
        assert _run(db.verify_vault_key(conn)) == "initialized"
    assert conn.canary and conn.canary.startswith("ENC:"), "канарейка обязана быть зашифрована"


def test_same_key_passes():
    with _with_key("ключ-один"):
        conn = _Conn(canary=token_vault.encrypt_token(db._VAULT_CANARY_PLAIN))
        assert _run(db.verify_vault_key(conn)) == "ok"


def test_changed_key_is_detected():
    """Главный случай: секреты шифровали одним ключом, стартуем с другим."""
    with _with_key("ключ-один"):
        stored = token_vault.encrypt_token(db._VAULT_CANARY_PLAIN)
    with _with_key("ключ-другой"):
        conn = _Conn(canary=stored)
        assert _run(db.verify_vault_key(conn)) == "changed"


def test_changed_key_message_reports_only_verified_scope(caplog):
    with _with_key("ключ-один"):
        stored = token_vault.encrypt_token(db._VAULT_CANARY_PLAIN)
    with _with_key("ключ-другой"):
        conn = _Conn(canary=stored)
        with caplog.at_level("ERROR"):
            _run(db.verify_vault_key(conn))
    text = '\n'.join(record.getMessage() for record in caplog.records
                     if record.name == vault_key_check.log.name and record.levelname == 'ERROR')
    for tbl in ("tg_accounts", "user_proxies", "bot_warehouse", "smm_panels"):
        assert tbl in text, f"в сообщении не названа таблица {tbl}"
    assert "TOKEN_ENCRYPTION_KEY" in text
    assert "Контрольная запись хранилища не прошла проверку" in text
    assert "Эта проверка не подтверждает, что остальные данные нечитаемы" in text
    assert "dry-run" in text and "--apply" not in text
    assert "КЛЮЧ ШИФРОВАНИЯ ИЗМЕНИЛСЯ" not in text


def test_canary_never_stored_in_plaintext():
    """В базу уходит шифротекст, а не сама строка — иначе проверка ничего не проверяет."""
    conn = _Conn(canary=None)
    with _with_key("ключ-один"):
        _run(db.verify_vault_key(conn))
    assert db._VAULT_CANARY_PLAIN not in conn.canary


def test_strict_mode_refuses_to_start():
    with _with_key("ключ-один"):
        stored = token_vault.encrypt_token(db._VAULT_CANARY_PLAIN)
    with _with_key("ключ-другой"):
        conn = _Conn(canary=stored)
        with pytest.raises(db.SchemaMigrationError, match='контрольная запись хранилища не прошла проверку'):
            _run(db.verify_vault_key(conn, strict=True))


def test_missing_table_does_not_block_startup():
    """Миграция ещё не легла — самопроверка молчит, но старт не ломает."""
    conn = _Conn(canary=None, table_missing=True)
    with _with_key("ключ-один"):
        assert _run(db.verify_vault_key(conn)) == "skipped"


def test_table_is_created_by_a_migration():
    """Таблицу заводит миграция, а не код при первом обращении.

    Создатель «по требованию» не оставляет следа в схеме: перестали его звать —
    и раздел молча исчезает. В этом репозитории на таком приёме уже терялся
    модуль «Воркфлоу».
    """
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1]
    files = [f for f in root.glob("schema*.sql")
             if "CREATE TABLE IF NOT EXISTS vault_key_check" in f.read_text(encoding="utf-8")]
    assert files, "нет миграции, создающей vault_key_check"

    import inspect

    src = inspect.getsource(db.verify_vault_key)
    assert "CREATE TABLE" not in src, "таблица создаётся в коде в обход миграции"


def test_legacy_plaintext_canary_is_not_mistaken_for_valid():
    """Строка без метки ENC: — не доказательство ключа.

    decrypt_token возвращает такое значение как есть (совместимость со старыми
    незашифрованными записями), поэтому канарейка, записанная в открытом виде,
    «совпала» бы при ЛЮБОМ ключе и проверка стала бы пустой.
    """
    conn = _Conn(canary="что-то-не-то")
    with _with_key("ключ-один"):
        assert _run(db.verify_vault_key(conn)) == "changed"


# ── Устаревшая контрольная запись при читаемых секретах ─────────────────────
#
# Прод Infragram, декабрь 2026: контрольную запись зашифровали в сентябре
# ключом, которого в связке больше нет, а все сессии, токены и прокси
# читались текущим ключом. Проверка падала на КАЖДОМ старте (десятки раз в
# день, по разу на выкладку) с трейсбеком «MAC check failed», и настоящую
# смену ключа за этим шумом уже не было бы видно. Теперь, когда запись не
# открылась, проверка смотрит на сами секреты.

class _SecretsConn(_Conn):
    """Заглушка с контрольной записью и колонками секретов."""

    def __init__(self, canary, secrets: dict[tuple[str, str], list[str]],
                 fetch_fails: bool = False):
        super().__init__(canary=canary)
        self.secrets = secrets
        self.fetch_fails = fetch_fails
        self.updates: list[tuple[str, tuple]] = []

    async def execute(self, q, *a):
        await super().execute(q, *a)
        if q.lstrip().startswith("UPDATE vault_key_check"):
            self.updates.append((q, a))
            if "canary=$2" in q and a[1] != self.canary:
                return "UPDATE 0"
            self.canary = a[0]
        return None

    async def fetch(self, q, *a):
        if self.fetch_fails:
            raise RuntimeError("connection lost")
        if "information_schema.columns" in q:
            return [{"table_name": t, "column_name": c} for (t, c) in self.secrets]
        for (t, c), values in self.secrets.items():
            if f'FROM "{t}"' in q and f'SELECT "{c}"' in q:
                return [{"v": v} for v in values[: a[0]]]
        raise AssertionError(f"неожиданный запрос: {q}")


def _stale_canary() -> str:
    with _with_key("ключ-сентября"):
        return token_vault.encrypt_token(db._VAULT_CANARY_PLAIN)


def test_stale_canary_is_repaired_when_every_secret_is_readable(caplog):
    """Главный случай: запись на старом ключе, данные — на текущем."""
    stale = _stale_canary()
    with _with_key("ключ-текущий"):
        secrets = {
            ("tg_accounts", "session_str"): [token_vault.encrypt_token(f"s{i}") for i in range(3)],
            ("user_proxies", "proxy_url"): [token_vault.encrypt_token("socks5://h:1")],
            ("bot_warehouse", "bot_token_enc"): [token_vault.encrypt_token("1:AA")],
        }
        conn = _SecretsConn(stale, secrets)
        with caplog.at_level("WARNING"):
            assert _run(db.verify_vault_key(conn, strict=True)) == "repaired"
        assert token_vault.try_decrypt(conn.canary) == db._VAULT_CANARY_PLAIN, \
            "контрольная запись обязана открываться текущим ключом"
        # Следующий старт проходит молча.
        assert _run(db.verify_vault_key(conn)) == "ok"
    q, args = conn.updates[0]
    assert "canary=$2" in q and args[1] == stale, "перезапись — только поверх того же старого значения"
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert not errors, "при читаемых секретах громкой ошибки быть не должно"
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "5" in text and "перезаписана" in text
    for value in ("s0", "socks5://h:1", "1:AA"):
        assert value not in text, "секреты не логируются"


def test_unreadable_secret_keeps_the_alarm_and_names_the_column(caplog):
    stale = _stale_canary()
    with _with_key("ключ-сентября"):
        old_session = token_vault.encrypt_token("старая-сессия")
    with _with_key("ключ-текущий"):
        secrets = {
            ("tg_accounts", "session_str"): [token_vault.encrypt_token("s1"), old_session],
            ("user_proxies", "proxy_url"): [token_vault.encrypt_token("socks5://h:1")],
        }
        conn = _SecretsConn(stale, secrets)
        with caplog.at_level("ERROR"):
            assert _run(db.verify_vault_key(conn)) == "changed"
        with pytest.raises(db.SchemaMigrationError):
            _run(db.verify_vault_key(conn, strict=True))
    assert conn.canary == stale, "при нечитаемых секретах запись не трогаем"
    assert not conn.updates
    text = "\n".join(r.getMessage() for r in caplog.records if r.levelname == "ERROR")
    assert "tg_accounts.session_str — 1" in text
    assert "user_proxies" in text  # прежний список для ручной проверки остаётся


def test_secrets_check_failure_keeps_the_alarm():
    """Не смогли прочитать секреты — не знаем, устарела запись или ключ."""
    stale = _stale_canary()
    with _with_key("ключ-текущий"):
        conn = _SecretsConn(stale, {}, fetch_fails=True)
        assert _run(db.verify_vault_key(conn)) == "changed"
    assert conn.canary == stale and not conn.updates


def test_missing_secret_columns_are_skipped():
    """Старая схема без части колонок: проверяем то, что есть."""
    stale = _stale_canary()
    with _with_key("ключ-текущий"):
        conn = _SecretsConn(stale, {("tg_accounts", "session_str"): [token_vault.encrypt_token("s")]})
        assert _run(db.verify_vault_key(conn)) == "repaired"


def test_canary_mismatch_does_not_print_token_vault_traceback(caplog):
    """Несовпадение записи — исход проверки, а не сбой: без трейсбека MAC check."""
    stale = _stale_canary()
    token_vault._last_decrypt_warn = 0.0
    with _with_key("ключ-текущий"):
        conn = _SecretsConn(stale, {("tg_accounts", "session_str"): [token_vault.encrypt_token("s")]})
        with caplog.at_level("WARNING"):
            _run(db.verify_vault_key(conn))
    assert not [r for r in caplog.records if r.name == token_vault.log.name], \
        "проверка записи не должна печатать предупреждение token_vault"
    assert not [r for r in caplog.records if r.exc_info], "трейсбека быть не должно"


def test_try_decrypt_contract():
    with _with_key("ключ-один"):
        enc = token_vault.encrypt_token("значение")
        assert token_vault.try_decrypt(enc) == "значение"
        assert token_vault.try_decrypt("plain") == "plain"
        assert token_vault.try_decrypt("") == ""
    with _with_key("ключ-другой"):
        assert token_vault.try_decrypt(enc) is None
